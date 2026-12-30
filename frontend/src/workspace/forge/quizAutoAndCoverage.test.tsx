// @vitest-environment jsdom
import { act, useEffect } from "react"
import * as cloudClient from "../../cloud/client"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { EvidenceCoverageNotice } from "./EvidenceCoverageNotice"
import { ExamPaperView } from "./ExamPaperView"
import { CuratedReportView } from "./CuratedReportView"
import { MindMapView } from "./MindMapView"
import { FlashcardDeckView } from "./FlashcardDeckView"
import { PaneActive } from "./paneActive"
import { InteractiveQuizView } from "./InteractiveQuizView"
import { QuizReader, quizAccuracy } from "./QuizReader"
import { bookAnswerIndex, restoreChoiceDraft } from "./choiceOptions"
import { PresentationView } from "./PresentationView"
import { AudioOverviewView } from "./AudioOverviewView"
import { InteractiveHtmlView } from "./InteractiveHtmlView"
import type { ForgeEvidenceCoverageResponse, QuizSession } from "./forgeApi"

let selectModel: (model: string, revision: string, supports?: boolean, reason?: string, preset?: string) => void

vi.mock("./ForgeModelPicker", () => ({
  ForgeModelPicker: ({
    onChange,
  }: {
    onChange?: (sel: Record<string, unknown>, meta: { outlineOptions?: unknown[]; available: boolean; label: string; preset_id?: string; supports_outline_routing?: boolean; outline_routing_unsupported_reason?: string }) => void
  }) => {
    useEffect(() => {
      selectModel = (model, revision, supports, reason, preset) => onChange?.(
        { provider_kind: "hub", provider_id: "p1", recipient_revision: revision, model },
        { available: true, label: model, preset_id: preset, outlineOptions: [{
          key: "flash", model_id: "deepseek-flash", provider_id: "s", recipient_revision: "s1",
          display_name: "Flash", provider_name: "直连",
        }], supports_outline_routing: supports, outline_routing_unsupported_reason: reason },
      )
      selectModel("deepseek-reasoner", "rev", true)
    }, [onChange])
    return <div data-testid="mock-model-picker">DeepSeek · deepseek-reasoner</div>
  },
}))

vi.mock("./ForgeSourcePicker", () => ({
  ForgeSourcePicker: ({ label }: { label?: string }) => (
    <div data-testid="mock-source-picker">{label ?? "sources"}</div>
  ),
  useForgeSourceSelection: () => ({
    sources: [
      {
        id: "src-exam",
        notebook_id: "nb-107",
        filename: "数据库训练卷.pdf",
        kind: "pdf",
        size: 3200,
        index_status: "ready",
        created_at: "2026-12-25T00:00:00Z",
        updated_at: "2026-12-25T00:00:00Z",
      },
      {
        id: "src-ans",
        notebook_id: "nb-107",
        filename: "解析答案.pdf",
        kind: "pdf",
        size: 42000,
        index_status: "ready",
        created_at: "2026-12-25T00:00:00Z",
        updated_at: "2026-12-25T00:00:00Z",
      },
    ],
    selectedSourceIds: ["src-exam", "src-ans"],
    setSelectedSourceIds: vi.fn(),
  }),
}))

const mockListQuizSessions = vi.fn().mockResolvedValue([])
const mockReview = vi.fn()
const mockConfirm = vi.fn()
const preview = {
  preview_id: "preview", digest: "digest", request_body: '{"model":"deepseek-flash"}',
  recipients: { generation: "主模型", selection: "选材端" }, expires_in: 120,
}
const mockEstimateCoverage = vi.fn()
const mockAnswerQuizQuestion = vi.fn()

vi.mock("./forgeApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./forgeApi")>()
  return {
    ...actual,
    listExamPapers: async () => [],
    listTtsOptions: async () => ({ models: [{ key: "voice", engine: "edge_tts", model_id: "edge-neural", display_name: "语音", voices: [] }] }),
    listPresentations: async () => [],
    listAudioOverviews: async () => [],
    listInteractiveHtmlArtifacts: async () => [],
    listReports: async () => [],
    listMindMaps: async () => [],
    fetchFlashcardDeck: async () => ({ cards: [], due_queue: [], total_cards: 0, due_count: 0 }),
    previewQuizOutline: (...args: unknown[]) => mockReview(...args),
    confirmQuizOutline: (...args: unknown[]) => mockConfirm(...args),
    listQuizSessions: (...args: unknown[]) => mockListQuizSessions(...args),
    estimateForgeEvidenceCoverage: (...args: unknown[]) => mockEstimateCoverage(...args),
    answerQuizQuestion: (...args: unknown[]) => mockAnswerQuizQuestion(...args),
  }
})

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
  mockListQuizSessions.mockReset().mockResolvedValue([])
  mockReview.mockReset().mockResolvedValue(preview)
  mockConfirm.mockReset().mockResolvedValue({ confirmation: "once" })
  mockAnswerQuizQuestion.mockReset()
  mockEstimateCoverage.mockReset().mockResolvedValue({
    source_count: 2,
    total_available_chars: 43_000,
    included_chars: 43_000,
    total_available_chunks: 63,
    included_chunks: 63,
    budget_chars: 64_000,
    budget_chunks: 128,
    model_context_window: 128_000,
    model_label: "DeepSeek · deepseek-reasoner",
    coverage_ratio: 1,
    truncated: false,
    pairing_active: false,
    per_source_coverage: [
      {
        source_id: "src-exam",
        title: "数据库训练卷.pdf",
        total_chars: 3_000,
        included_chars: 3_000,
        total_chunks: 8,
        included_chunks: 8,
        coverage_ratio: 1,
        truncated: false,
      },
      {
        source_id: "src-ans",
        title: "解析答案.pdf",
        total_chars: 40_000,
        included_chars: 40_000,
        total_chunks: 55,
        included_chunks: 55,
        coverage_ratio: 1,
        truncated: false,
      },
    ],
  } satisfies ForgeEvidenceCoverageResponse)
})

afterEach(() => {
  vi.useRealTimers()
  act(() => {
    root.unmount()
  })
  container.remove()
})

describe("EvidenceCoverageNotice", () => {
  it("keeps manual expansion on refresh, ignores stale results and pins warnings even with zero available text", async () => {
    vi.useFakeTimers()
    const render = (hint:string) => act(() => root.render(
      <EvidenceCoverageNotice notebookId="nb-107" toolKind="quiz" sourceIds={["src-exam","src-ans"]} queryHint={hint} />,
    ))
    const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(181) })
    render("first")
    await tick()
    const toggle = () => container.querySelector<HTMLButtonElement>('[data-testid="evidence-coverage-toggle"]')!
    act(() => toggle().click())
    let late!: (value: unknown) => void
    mockEstimateCoverage.mockImplementationOnce(() => new Promise(resolve => { late = resolve }))
    render("second")
    expect(toggle().getAttribute("aria-expanded")).toBe("true")
    expect(container.textContent).toContain("更新中")
    await tick()
    render("third")
    await tick()
    expect(toggle().getAttribute("aria-expanded")).toBe("true")
    await act(async () => late({included_chars:0,total_available_chars:0,model_warning:"过期"}))
    expect(container.textContent).not.toContain("过期")
    mockEstimateCoverage.mockResolvedValueOnce({included_chars:0,total_available_chars:0,model_warning:"授权已过期",chapter_gaps:["第一章"]})
    render("fourth")
    await tick()
    const alert = container.querySelector('[role="alert"]')!
    expect(alert.textContent).toContain("授权已过期")
    expect(alert.textContent).toContain("缺少必读内容：第一章")
    expect(alert.textContent).toContain("预计送入 0 字")
    render("fifth")
    expect(container.textContent).toContain("授权已过期")
    act(() => root.render(<EvidenceCoverageNotice notebookId="nb-other" toolKind="quiz" sourceIds={["other"]} />))
    expect(container.textContent).not.toContain("授权已过期")
  })

  it("isolates estimates across workspaces, source sets and tiers even when notebook ids are reused", async () => {
    vi.useFakeTimers()
    const identity = vi.spyOn(cloudClient, "account")
    const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(181) })
    const show = (source = "s", extended = false) => act(() => root.render(
      <EvidenceCoverageNotice notebookId="shared-id" toolKind="quiz" sourceIds={[source]}
        budgetTier={extended ? "extended" : "standard"} />,
    ))
    try {
      identity.mockReturnValue({ workspace_id: "one", name: "demo", allow_web_search: 0 })
      show()
      await tick()
      expect(container.textContent).toContain("预计送入")
      identity.mockReturnValue({ workspace_id: "two", name: "demo", allow_web_search: 0 })
      show()
      expect(container.textContent).toBe("")
      await tick()
      expect(container.textContent).toContain("预计送入")
      show("other")
      expect(container.textContent).toBe("")
      await tick()
      show("other", true)
      expect(container.textContent).toBe("")
    } finally {
      identity.mockRestore()
    }
  })

  it("distinguishes intentional exclusions from failed admissions in 18 selected files", () => {
    const render = (empty:boolean, required = false) => {
      const data = {
        scope_mode:"strict_scope", scope_source_count:3, scope_available_chars:300,
        source_count:18, total_available_chars:18000, included_chars:empty ? 200 : 300,
        chapter_gaps:required ? ["必读冲突"] : [], truncated:empty,
        per_source_coverage:Array.from({length:18}, (_,i) => ({
          source_id:String(i),title:"课件"+i,total_chars:100,included_chars:i<3 && !(empty && i===2)?100:0,
          scope_excluded:i>=3,
        })),
      }
      act(() => root.render(<EvidenceCoverageNotice notebookId="a" toolKind="quiz" sourceIds={[]}
        coverageOverride={data as unknown as ForgeEvidenceCoverageResponse}/>))
    }
    render(false)
    expect(container.querySelector('[role="alert"]')).toBeNull()
    expect(container.textContent).toContain("已聚焦 3/18 份")
    expect(container.textContent).toContain("100%")
    render(true)
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("课件2")
    expect(container.textContent).not.toContain("课件3")
    render(false,true)
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("必读冲突")
  })

  it("renders green full-coverage notice when all selected sources fit", () => {
    const fullCoverage: ForgeEvidenceCoverageResponse = {
      source_count: 2,
      total_available_chars: 43_000,
      included_chars: 43_000,
      total_available_chunks: 63,
      included_chunks: 63,
      budget_chars: 64_000,
      budget_chunks: 128,
      model_context_window: 128_000,
      estimated_evidence_tokens: 32_000,
      model_label: "DeepSeek",
      coverage_ratio: 1,
      truncated: false,
      pairing_active: false,
      per_source_coverage: [],
    }
    act(() => {
      root.render(
        <EvidenceCoverageNotice
          notebookId="nb-107"
          toolKind="quiz"
          sourceIds={["s1", "s2"]}
          coverageOverride={fullCoverage}
        />,
      )
    })

    const notice = container.querySelector('[data-testid="evidence-coverage-notice"]')
    expect(notice).not.toBeNull()
    expect(notice?.getAttribute("data-state")).toBe("full")
    expect(notice?.textContent).toContain("资料预计送入 100%")
    expect(notice?.textContent).toContain("预计窗口占用 25%")
    act(() => container.querySelector<HTMLButtonElement>('[data-testid="evidence-coverage-toggle"]')!.click())
    expect(notice?.textContent).toContain("已选 2 份资料共 4.3 万字")
    expect(notice?.textContent).toContain("实际送入与整次请求占用未知")
    expect(notice?.textContent).toContain("128K 上下文")
  })

  it("renders amber truncation warning with filename, percentage, and pairing hint", () => {
    const truncatedCoverage: ForgeEvidenceCoverageResponse = {
      source_count: 2,
      total_available_chars: 43_000,
      included_chars: 19_800,
      total_available_chunks: 63,
      included_chunks: 28,
      budget_chars: 16_000,
      budget_chunks: 32,
      model_context_window: 32_768,
      model_label: "Ollama",
      coverage_ratio: 0.46,
      truncated: true,
      pairing_active: true,
      per_source_coverage: [
        {
          source_id: "s1",
          title: "期末训练卷.pdf",
          total_chars: 3_000,
          included_chars: 3_000,
          total_chunks: 8,
          included_chunks: 8,
          coverage_ratio: 1,
          truncated: false,
        },
        {
          source_id: "s2",
          title: "解析答案.pdf",
          total_chars: 40_000,
          included_chars: 16_800,
          total_chunks: 55,
          included_chunks: 20,
          coverage_ratio: 0.42,
          truncated: true,
        },
      ],
    }

    act(() => {
      root.render(
        <EvidenceCoverageNotice
          notebookId="nb-107"
          toolKind="quiz"
          sourceIds={["s1", "s2"]}
          coverageOverride={truncatedCoverage}
        />,
      )
    })

    const notice = container.querySelector('[data-testid="evidence-coverage-notice"]')
    expect(notice).not.toBeNull()
    expect(notice?.getAttribute("data-state")).toBe("truncated")
    expect(notice?.textContent).toContain("资料预计送入 46%")
    expect(notice?.textContent).toContain("窗口占用未知")
    expect(notice?.textContent).not.toContain("解析答案.pdf")
    const toggle = container.querySelector<HTMLButtonElement>('[data-testid="evidence-coverage-toggle"]')!
    expect(toggle.getAttribute("aria-expanded")).toBe("false")
    act(() => toggle.click())
    expect(toggle.getAttribute("aria-expanded")).toBe("true")
    expect(notice?.textContent).toContain("解析答案.pdf")
    expect(notice?.textContent).toContain("42%")
    expect(notice?.textContent).toContain("1.7 万字 / 4.0 万字")
    expect(notice?.textContent).toContain("32K 上下文")
    expect(notice?.textContent).toContain("已启用原卷题号锚点配对")
    expect(container.querySelector('[data-testid="evidence-coverage-advice"]')?.textContent).toContain(
      "建议切换更大上下文模型",
    )
  })

  it("folds 14 truncated files to 0 rows by default on narrow viewports (<600px) and expands into scrollable compact list", () => {
    const origMatchMedia = window.matchMedia
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query.includes("600px"),
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }))
    try {
      const items = Array.from({ length: 14 }, (_, i) => ({
        source_id: `p-${i + 1}`,
        title: `第${String(i + 1).padStart(2, "0")}讲_信号与系统.pptx`,
        total_chars: 26_000,
        included_chars: 4_800,
        total_chunks: 45,
        included_chunks: 24,
        coverage_ratio: 0.18,
        truncated: true,
      }))
      const coverage: ForgeEvidenceCoverageResponse = {
        source_count: 14,
        total_available_chars: 364_000,
        included_chars: 67_200,
        total_available_chunks: 630,
        included_chunks: 336,
        budget_chars: 86_000,
        budget_chunks: 144,
        model_context_window: 200_000,
        model_label: "GPT-5.2",
        coverage_ratio: 0.18,
        truncated: true,
        pairing_active: false,
        per_source_coverage: items,
      }
      act(() => {
        root.render(
          <EvidenceCoverageNotice
            notebookId="nb-136"
            toolKind="quiz"
            sourceIds={items.map((x) => x.source_id)}
            coverageOverride={coverage}
          />,
        )
      })
      // Collapsed by default on narrow screen (0 detail rows), single deduplicated advice footer
      expect(container.querySelector('[data-testid="evidence-coverage-details"]')).toBeNull()
      const advice = container.querySelectorAll('[data-testid="evidence-coverage-advice"]')
      expect(advice.length).toBe(0)
      const toggle = container.querySelector<HTMLButtonElement>('[data-testid="evidence-coverage-toggle"]')!
      expect(toggle).not.toBeNull()
      expect(toggle.textContent).toContain("查看明细 (14)")

      // Click to expand: 14 compact rows inside scrollable container, advice still only once
      act(() => {
        toggle.click()
      })
      const list = container.querySelector<HTMLElement>('[data-testid="evidence-coverage-details"]')!
      expect(list).not.toBeNull()
      expect(list.classList.contains("is-scrollable")).toBe(true)
      expect(list.querySelectorAll(".sn-evidence-coverage-file-row").length).toBe(14)
      expect(container.textContent?.match(/建议切换更大上下文模型/g)?.length).toBe(1)
    } finally {
      window.matchMedia = origMatchMedia
    }
  })

  it("pins 0% blocking files permanently at top while keeping non-0% truncated files separately foldable", () => {
    const items = [
      {
        source_id: "zero-1",
        title: "零送入超大资料.pdf",
        total_chars: 120_000,
        included_chars: 0,
        total_chunks: 200,
        included_chunks: 0,
        coverage_ratio: 0,
        truncated: true,
      },
      ...Array.from({ length: 13 }, (_, i) => ({
        source_id: `part-${i + 1}`,
        title: `普通课件${i + 1}.pptx`,
        total_chars: 20_000,
        included_chars: 4_000,
        total_chunks: 40,
        included_chunks: 18,
        coverage_ratio: 0.2,
        truncated: true,
      })),
    ]
    const coverage: ForgeEvidenceCoverageResponse = {
      source_count: 14,
      total_available_chars: 380_000,
      included_chars: 52_000,
      total_available_chunks: 720,
      included_chunks: 234,
      budget_chars: 86_000,
      budget_chunks: 144,
      model_context_window: 200_000,
      model_label: "GPT-5.2",
      coverage_ratio: 0.14,
      truncated: true,
      pairing_active: false,
      per_source_coverage: items,
    }
    act(() => {
      root.render(
        <EvidenceCoverageNotice
          notebookId="nb-136"
          toolKind="quiz"
          sourceIds={items.map((x) => x.source_id)}
          coverageOverride={coverage}
        />,
      )
    })
    const notice = container.querySelector('[data-testid="evidence-coverage-notice"]')!
    expect(notice.getAttribute("role")).toBe("alert")
    expect(notice.getAttribute("data-state")).toBe("blocking")
    // The 0% file is always directly visible; the 13 partial files are folded behind toggle
    const blockingList = container.querySelector('[data-testid="evidence-coverage-blocking-list"]')!
    expect(blockingList.textContent).toContain("零送入超大资料.pdf")
    expect(blockingList.querySelectorAll(".sn-evidence-coverage-file-row").length).toBe(1)
    expect(container.querySelector('[data-testid="evidence-coverage-details"]')).toBeNull()
    const toggle = container.querySelector<HTMLButtonElement>('[data-testid="evidence-coverage-toggle"]')!
    expect(toggle.textContent).toContain("查看其余截断 (13)")
    act(() => {
      toggle.click()
    })
    expect(
      container.querySelectorAll('[data-testid="evidence-coverage-details"] .sn-evidence-coverage-file-row').length,
    ).toBe(13)
  })
})

describe("InteractiveQuizView auto count & import-paper preset", () => {
  it("starts without a separate selector or standing consent", async () => {
    await act(async () => {
      root.render(<InteractiveQuizView notebookId="nb-107" notebookTitle="陶艺" focusMode="create"
        initialExtraPrompt="重点釉色及其先修" />)
    })
    const row = container.querySelector('[data-testid="quiz-outline-routing"]')!
    expect(row.textContent).toContain("本地匹配")
    expect(row.textContent).toContain("选材模型")
    expect(row.querySelector('[role="switch"]')).toBeNull()
  })

  async function chooseSelector() {
    const start = vi.fn().mockResolvedValue(undefined)
    await act(async () => {
      root.render(<InteractiveQuizView notebookId="nb-107" notebookTitle="陶艺" focusMode="create"
        initialExtraPrompt="重点釉色及其先修" onStartForgeJob={start} />)
    })
    const row = container.querySelector('[data-testid="quiz-outline-routing"]')!
    act(() => row.querySelector<HTMLButtonElement>('[role="combobox"]')!.click())
    act(() => Array.from(document.querySelectorAll<HTMLElement>('[role="option"]'))
      .find(el => el.textContent?.includes("Flash"))!.click())
    const field = row.querySelector("textarea")!
    expect(field.value).toBe("")
    const fill = (text: string) => act(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(field, text)
      field.dispatchEvent(new Event("input", { bubbles: true }))
    })
    fill("只发这个")
    expect(mockReview).not.toHaveBeenCalled()
    const review = () => act(async () => { row.querySelector<HTMLButtonElement>("button:not([role])")!.click() })
    const submit = container.querySelector<HTMLButtonElement>('[data-testid="quiz-generate-btn"]')!
    expect(submit.disabled).toBe(true)
    return { row, start, fill, review, submit }
  }

  it("requires an exact preview and one approval, independent of main eligibility", async () => {
    const { row, start, review, submit } = await chooseSelector()
    act(() => selectModel("gemini-4-neon", "v1", false, undefined, "agy_cli"))
    await review()
    expect(row.querySelector("pre")?.textContent).toBe(preview.request_body)
    expect(row.textContent).toMatch(/额外计费.*超时仍可能计费/)
    expect(row.textContent).toMatch(/主模型.*选材端/)
    expect(mockConfirm).not.toHaveBeenCalled()
    act(() => row.querySelector("input")!.click())
    await act(async () => { submit.click() })
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    expect(start.mock.calls[0][2]).toMatchObject({ model: "gemini-4-neon", grounding_strategy: "llm_outline",
      outline_selector: { provider_id: "s", recipient_revision: "s1", query: "只发这个" }, outline_confirmation: "once" })
    expect(row.querySelector("input")).toBeNull()
    expect(submit.disabled).toBe(true)
  })

  it("discards stale previews, confirmations and round-trip model changes", async () => {
    const { row, start, fill, review, submit } = await chooseSelector()
    let finish!: (arg: unknown) => void
    mockReview.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await review()
    fill("改范围")
    fill("只发这个")
    await act(async () => finish(preview))
    expect(row.querySelector("pre")).toBeNull()
    await review()
    act(() => row.querySelector("input")!.click())
    act(() => selectModel("other", "v2", false))
    act(() => selectModel("deepseek-reasoner", "rev", true))
    expect(row.querySelector("input")).toBeNull()
    await review()
    act(() => row.querySelector("input")!.click())
    mockConfirm.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await act(async () => submit.click())
    act(() => selectModel("deepseek-reasoner", "new-account", true))
    await act(async () => finish({ confirmation: "late" }))
    expect(start).not.toHaveBeenCalled()
  })

  it("discloses skipped materials separately from the generation recipient before consent", async () => {
    const { row, review, submit } = await chooseSelector()
    mockReview.mockResolvedValueOnce({ ...preview, skipped_source_count: 2, incomplete: true })
    await review()
    expect(row.textContent).toContain("跳过 2 份无目录资料")
    expect(row.textContent).toContain("正文和短摘不会发给选材模型")
    expect(row.textContent).toContain("本地匹配")
    expect(row.textContent).toContain("出题模型")
    expect(submit.disabled).toBe(true)
    expect(mockConfirm).not.toHaveBeenCalled()
  })

  it("expires approvals and never submits a scan-only preview", async () => {
    vi.useFakeTimers()
    const { row, review, submit, start } = await chooseSelector()
    await review()
    act(() => row.querySelector("input")!.click())
    expect(submit.disabled).toBe(false)
    await act(async () => { await vi.advanceTimersByTimeAsync(120001) })
    expect(row.querySelector("pre")).toBeNull()
    expect(submit.disabled).toBe(true)
    mockReview.mockResolvedValueOnce({ request_body: null, reason: "scan_local_only", skipped_source_count: 2 })
    await review()
    expect(row.textContent).toContain("跳过 2 份无目录资料")
    expect(row.textContent).not.toContain("自动改用")
    expect(row.textContent).toContain("请切换至本地匹配")
    expect(row.querySelector("input")).toBeNull()
    expect(submit.disabled).toBe(true)
    expect(start).not.toHaveBeenCalled()
    expect(mockConfirm).not.toHaveBeenCalled()
    expect(mockEstimateCoverage.mock.calls.at(-1)?.[1].outline_selector).toBeUndefined()
  })

  it("switches to auto mode via 原卷导入 preset, hides fixed count steppers, and submits auto payload", async () => {
    vi.useFakeTimers()
    const onStartForgeJob = vi.fn().mockResolvedValue(undefined)

    await act(async () => {
      root.render(
        <InteractiveQuizView
          notebookId="nb-107"
          notebookTitle="数据库系统"
          focusMode="create"
          onStartForgeJob={onStartForgeJob}
        />,
      )
      await Promise.resolve()
    })

    // Advance debounce for evidence coverage fetch
    await act(async () => {
      vi.advanceTimersByTime(250)
      await Promise.resolve()
    })

    // Initially in fixed mode: manual count steppers visible
    expect(container.querySelector('[data-testid="quiz-auto-mode-panel"]')).toBeNull()
    expect(container.querySelector('[data-testid="evidence-coverage-notice"]')?.getAttribute("data-state")).toBe("full")

    const tiers = container.querySelectorAll<HTMLButtonElement>('[aria-label="资料预算"] button')
    expect(tiers).toHaveLength(2)
    expect(tiers[0].getAttribute("aria-pressed")).toBe("true")
    act(() => tiers[1].click())
    await act(async () => { await vi.advanceTimersByTimeAsync(181) })
    expect(mockEstimateCoverage.mock.calls.at(-1)?.[1]).toMatchObject({budget_tier:"extended"})

    // Click 原卷导入 quick preset chip
    const presetBtn = container.querySelector<HTMLButtonElement>('[data-testid="quiz-preset-import-paper"]')
    expect(presetBtn).not.toBeNull()
    await act(async () => {
      presetBtn!.click()
      await Promise.resolve()
    })

    // Auto panel appears with plain-language explanation and manual steppers are folded
    const autoPanel = container.querySelector('[data-testid="quiz-auto-mode-panel"]')
    expect(autoPanel).not.toBeNull()
    expect(autoPanel?.textContent).toContain("自动识别原卷全部题目与题型，无需手猜题数")
    expect(presetBtn?.getAttribute("aria-pressed")).toBe("true")

    // Submit quiz job
    const submitBtn = container.querySelector<HTMLButtonElement>('[data-testid="quiz-generate-btn"]')
    expect(submitBtn).not.toBeNull()
    expect(submitBtn?.disabled).toBe(false)
    await act(async () => {
      submitBtn!.click()
      await Promise.resolve()
    })

    expect(onStartForgeJob).toHaveBeenCalledTimes(1)
    const [kind, title, payload] = onStartForgeJob.mock.calls[0]
    expect(kind).toBe("quiz")
    expect(title).toBe("数据库系统 · 即时刷题（跟随参考资料）")
    expect(payload).toMatchObject({
      budget_tier: "extended",
      mode: "instant",
      count_mode: "auto",
      auto_strategy: "follow_source",
      creativity_level: 1,
      counts: {},
      max_total_count: 60,
    })
  })
})

describe("QuizReader & InteractiveQuizView give-up ('我不会') button", () => {
  const makeSession = (mode: "instant" | "mock", graded = false): QuizSession => ({
    id: `quiz-giveup-${mode}`,
    notebook_id: "nb-107",
    title: "操作系统随堂测验",
    mode,
    difficulty: "L2",
    generation_mode: "llm",
    config: {},
    questions: [
      {
        index: 0,
        type: "single_choice",
        stem: "下列哪种页面置换算法可能出现 Belady 异常？",
        options: ["A. FIFO", "B. LRU", "C. OPT", "D. LFU"],
        answer: mode === "mock" && !graded ? null : "A",
        explanation: mode === "mock" && !graded ? "" : "FIFO 不满足栈性质，可能触发 Belady 异常。",
        hint: "思考哪些算法满足栈属性。",
        knowledge_point: "页面置换",
        source_citation: "OS.pdf",
      },
    ],
    answers: graded
      ? {
          "0": {
            user_answer: null,
            is_correct: false,
            answered_at: "2026-12-25T15:00:00Z",
            give_up: true,
          },
        }
      : {},
    score: graded ? 0 : null,
    total_count: 1,
    correct_count: 0,
    status: graded ? "completed" : "in_progress",
    source_ids: [],
    created_at: "2026-12-25T15:00:00Z",
    updated_at: "2026-12-25T15:00:00Z",
    completed_at: graded ? "2026-12-25T15:00:00Z" : null,
  })

  it("renders '我不会' beside '提示' in instant mode, sends give_up: true, and reveals answer & explanation", async () => {
    const initial = makeSession("instant", false)
    const graded = makeSession("instant", true)
    mockListQuizSessions.mockResolvedValue([initial])
    mockAnswerQuizQuestion.mockResolvedValue({
      session: graded,
      question_index: 0,
      is_correct: false,
      expected_answer: "A",
      explanation: "FIFO 不满足栈性质，可能触发 Belady 异常。",
      mistake_recorded: true,
      retry_correct_count: 0,
    })

    await act(async () => {
      root.render(
        <InteractiveQuizView
          notebookId="nb-107"
          notebookTitle="操作系统"
          focusMode="view"
          focusSessionId={initial.id}
        />,
      )
      await Promise.resolve()
    })

    const hintBar = container.querySelector(".sn-study-hint-bar")
    expect(hintBar).not.toBeNull()
    expect(hintBar?.textContent).toContain("提示")
    const giveUpBtn = hintBar?.querySelector<HTMLButtonElement>('[data-testid="quiz-give-up-0"]')
    expect(giveUpBtn).not.toBeNull()
    expect(giveUpBtn?.textContent).toContain("我不会")

    await act(async () => {
      giveUpBtn!.click()
      await Promise.resolve()
    })

    expect(mockAnswerQuizQuestion).toHaveBeenCalledWith("nb-107", initial.id, {
      question_index: 0,
      user_answer: null,
      self_correct: undefined,
      give_up: true,
    })
    expect(container.querySelector('[data-testid="quiz-give-up-0"]')).toBeNull()
    const explanation = container.querySelector('[data-testid="quiz-explanation-0"]')
    expect(explanation).not.toBeNull()
    expect(explanation?.textContent).toContain("未作答（我不会）")
    expect(explanation?.textContent).toContain("FIFO 不满足栈性质")
  })

  it("keeps legacy drafts and book keys attached to their original content", () => {
    const options = ["**C.** 七", "- **A.** 八", "**D**. 九", "**B. 十**"]
    expect(restoreChoiceDraft(options, ["A", "D"])).toEqual(["C", "B"])
    expect(bookAnswerIndex(options, "C", "single_choice")).toBe(0)
    expect(bookAnswerIndex(options, "十", "single_choice")).toBe(3)
    expect(bookAnswerIndex(options, "C. 九", "single_choice")).toBe(-1)
    expect(bookAnswerIndex(["C", "D", "B", "A"], "C", "single_choice")).toBe(-1)
    expect(restoreChoiceDraft(["**C.** 七", "A. 八"], "A")).toBeUndefined()
  })

  it("refuses a merged label in old snapshots and matches full-width labels", () => {
    const merged = ["**C**. 蓝色", "**A**. 黄色\nC) 红色", "**D**. 绿色"]
    expect(bookAnswerIndex(merged, "C", "single_choice")).toBe(-1)
    expect(restoreChoiceDraft(merged, "A")).toBeUndefined()
    expect(bookAnswerIndex(["Ｃ．红", "Ａ）黄", "Ｂ：蓝"], "Ｃ", "single_choice")).toBe(0)
    expect(bookAnswerIndex(["（Ｃ）红", "*A*. 黄", "Ｂ：蓝"], "Ｃ", "single_choice")).toBe(0)
    expect(bookAnswerIndex(["（Ｃ）红", "*A*. Ｃ", "Ｂ：蓝"], "C", "single_choice")).toBe(-1)
    expect(bookAnswerIndex(["C. 红", "A. *红*"], "C", "single_choice")).toBe(-1)
  })

  it.each(["　C)", "C　)", "（**C**）", "（ __Ｃ__ ）", "•\u00a0(*c*)"])("decodes nested and indented labels %s", mark => {
    const merged = ["C. 蓝", "A. 黄\n" + mark + " 红", "D. 绿"]
    expect(bookAnswerIndex(merged, "C", "single_choice")).toBe(-1)
    expect(restoreChoiceDraft(merged, "A")).toBeUndefined()
    expect(bookAnswerIndex(["A. 黄", mark + " 红", "D. 绿"], "C", "single_choice")).toBe(1)
  })

  it.each([false, true])("uses the displayed letter when shuffled (multi=%s)", multi => {
    const session = makeSession("instant")
    const question = session.questions[0]
    question.options = ["**C.** 七", "- A. **八**", "* **D.** 九", "B. 十"]
    question.type = multi ? "multiple_choice" : "single_choice"
    question.answer = multi ? ["C", "D"] : "C"
    const onGrade = vi.fn()
    const render = () => act(() => root.render(
      <QuizReader session={session} sources={[]} busy={false} collecting={false}
        onReference={vi.fn()} onGrade={onGrade} onCollect={vi.fn()} onSubmit={vi.fn()} onDelete={vi.fn()} />,
    ))
    render()
    const options = Array.from(container.querySelectorAll<HTMLButtonElement>(".sn-study-option"))
    expect(options.map(o => o.textContent)).toEqual(["C七", "A八", "D九", "B十"])
    act(() => options[0].click())
    if (multi) act(() => options[2].click())
    const confirm = Array.from(container.querySelectorAll("button")).find(b => b.textContent?.startsWith("确认"))
    if (confirm) act(() => confirm.click())
    expect(onGrade).toHaveBeenCalledWith(0, question.answer)
    session.answers = { 0: { user_answer: question.answer, is_correct: true, answered_at: session.created_at } }
    render()
    expect(options.map(o => o.dataset.state)).toEqual(["correct", "", multi ? "correct" : "", ""])
  })

  it("does NOT render '我不会' button in mock quiz mode", () => {
    const mockSession = makeSession("mock", false)
    act(() => {
      root.render(
        <QuizReader
          session={mockSession}
          sources={[]}
          busy={false}
          collecting={false}
          onReference={vi.fn()}
          onGrade={vi.fn()}
          onCollect={vi.fn()}
          onSubmit={vi.fn()}
          onDelete={vi.fn()}
        />,
      )
    })

    expect(container.querySelector('[data-testid="quiz-give-up-0"]')).toBeNull()
  })

  it("blocks empty mock quiz submission and requires confirmation on partial submission even on desktop (C13)", () => {
    const origShowModal = HTMLDialogElement.prototype.showModal
    const origClose = HTMLDialogElement.prototype.close
    HTMLDialogElement.prototype.showModal = function () {
      this.setAttribute("open", "")
    }
    HTMLDialogElement.prototype.close = function () {
      this.removeAttribute("open")
    }
    try {
      const base = makeSession("mock", false)
      const twoQuestionMock: QuizSession = {
        ...base,
        id: "quiz-mock-c13",
        total_count: 2,
        questions: [
          base.questions[0],
          {
            index: 1,
            type: "true_false",
            stem: "LRU 满足栈属性。",
            options: ["正确", "错误"],
            answer: null,
            explanation: "",
            hint: "",
            knowledge_point: "页面置换",
            source_citation: "OS.pdf",
          },
        ],
      }
      const onSubmit = vi.fn()
      act(() => {
        root.render(
          <div data-fusion="desktop">
            <QuizReader
              session={twoQuestionMock}
              sources={[]}
              busy={false}
              collecting={false}
              onReference={vi.fn()}
              onGrade={vi.fn()}
              onCollect={vi.fn()}
              onSubmit={onSubmit}
              onDelete={vi.fn()}
            />
          </div>,
        )
      })

      // 1. 0 answered: button MUST be disabled and cannot lock empty mock paper
      const submitBtn = container.querySelector<HTMLButtonElement>('[data-testid="quiz-mock-submit-btn"]')
      expect(submitBtn).not.toBeNull()
      expect(submitBtn?.disabled).toBe(true)
      act(() => submitBtn?.click())
      expect(onSubmit).not.toHaveBeenCalled()

      // 2. Answer 1 of 2 questions: clicking submit on desktop MUST open confirmation dialog, not submit directly
      const firstOpt = container.querySelector<HTMLButtonElement>(".sn-study-option")
      expect(firstOpt).not.toBeNull()
      act(() => firstOpt!.click())
      expect(submitBtn?.disabled).toBe(false)
      act(() => submitBtn!.click())
      expect(onSubmit).not.toHaveBeenCalled()
      expect(document.body.textContent).toContain("还有 1 题未作答")

      // Clicking "继续检查" cancels without submitting
      const cancelBtn = Array.from(document.querySelectorAll("button")).find((b) => b.textContent === "继续检查")
      expect(cancelBtn).toBeDefined()
      act(() => cancelBtn!.click())
      expect(onSubmit).not.toHaveBeenCalled()

      // Clicking submit then "确认交卷" calls onSubmit with drafts
      act(() => submitBtn!.click())
      const confirmBtn = Array.from(document.querySelectorAll("button")).find((b) => b.textContent === "确认交卷")
      expect(confirmBtn).toBeDefined()
      act(() => confirmBtn!.click())
      expect(onSubmit).toHaveBeenCalledTimes(1)
    } finally {
      HTMLDialogElement.prototype.showModal = origShowModal
      HTMLDialogElement.prototype.close = origClose
    }
  })

  it("renders traceable source-key conflict alert and disables blind grading (A03)", () => {
    const conflicted = makeSession("instant", false)
    conflicted.questions[0] = {
      ...conflicted.questions[0],
      source_key_conflict: true,
      source_key_conflict_reason: "第 1 题题钥与原文明确结论直接冲突。",
      source_key_evidence: "原文：InnoDB 默认数据页大小为 16384 字节。",
    }
    const onGrade = vi.fn()
    act(() => {
      root.render(
        <QuizReader
          session={conflicted}
          sources={[]}
          busy={false}
          collecting={false}
          onReference={vi.fn()}
          onGrade={onGrade}
          onCollect={vi.fn()}
          onSubmit={vi.fn()}
          onDelete={vi.fn()}
        />,
      )
    })

    const conflictBox = container.querySelector('[data-testid="quiz-source-conflict-0"]')
    expect(conflictBox).not.toBeNull()
    expect(conflictBox?.textContent).toContain("题钥与原文明确结论直接冲突")
    expect(conflictBox?.textContent).toContain("16384 字节")
    expect(container.querySelectorAll(".sn-study-option").length).toBe(0)
    expect(onGrade).not.toHaveBeenCalled()
  })

  it.each(["fill_blank", "short_answer"] as const)(
    "renders source-key conflict alert BEFORE %s input without dead input or submit button (P1-1)",
    (qtype) => {
      const conflicted = makeSession("instant", false)
      conflicted.questions[0] = {
        ...conflicted.questions[0],
        type: qtype,
        options: [],
        answer: "4096 字节",
        source_key_conflict: true,
        source_key_conflict_reason: "第 1 题题钥与原文明确数值直接冲突。",
        source_key_evidence: "原文：InnoDB 默认数据页大小为 16384 字节。",
      }
      act(() => {
        root.render(
          <QuizReader
            session={conflicted}
            sources={[]}
            busy={false}
            collecting={false}
            onReference={vi.fn()}
            onGrade={vi.fn()}
            onCollect={vi.fn()}
            onSubmit={vi.fn()}
            onDelete={vi.fn()}
          />,
        )
      })

      const conflictBox = container.querySelector('[data-testid="quiz-source-conflict-0"]')
      expect(conflictBox).not.toBeNull()
      expect(conflictBox?.textContent).toContain("题钥与原文明确数值直接冲突")
      expect(conflictBox?.textContent).toContain("16384 字节")
      expect(container.querySelector(".sn-study-fill")).toBeNull()
      expect(container.querySelector("textarea")).toBeNull()
      const submitBtn = Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("提交判定") || b.textContent?.includes("提交并查看参考答案"),
      )
      expect(submitBtn).toBeUndefined()
    },
  )

  it("excludes source-conflicted items from mixed mock quiz unanswered count and accuracy (P1-1)", () => {
    const base = makeSession("mock", false)
    const mixedPending: QuizSession = {
      ...base,
      id: "quiz-mixed-mock-p11",
      total_count: 2,
      questions: [
        {
          ...base.questions[0],
          index: 0,
          source_key_conflict: true,
          source_key_conflict_reason: "第 1 题题钥与原文冲突。",
          source_key_evidence: "原文：3 次握手。",
        },
        {
          index: 1,
          type: "single_choice",
          stem: "HTTP 404 表示什么？",
          options: ["A. 成功", "B. 资源未找到", "C. 重定向", "D. 服务端错误"],
          answer: null,
          explanation: "",
          hint: "",
          knowledge_point: "HTTP状态码",
          source_citation: "协议.md",
        },
      ],
    }
    const onSubmit = vi.fn()
    act(() => {
      root.render(
        <div data-fusion="desktop">
          <QuizReader
            session={mixedPending}
            sources={[]}
            busy={false}
            collecting={false}
            onReference={vi.fn()}
            onGrade={vi.fn()}
            onCollect={vi.fn()}
            onSubmit={onSubmit}
            onDelete={vi.fn()}
          />
        </div>,
      )
    })

    // Navigate to question 2 and answer it
    const q2Nav = container.querySelector<HTMLButtonElement>('button[aria-label^="第 2 题"]')
    expect(q2Nav).not.toBeNull()
    act(() => q2Nav!.click())
    const opts = container.querySelectorAll<HTMLButtonElement>(".sn-study-option")
    expect(opts.length).toBe(4)
    act(() => opts[1].click())

    // 1 of 1 gradable question answered -> must NOT claim "还有 1 题未作答" and submits cleanly
    expect(container.textContent).not.toContain("还有 1 题未作答")
    expect(container.textContent).toContain("全部 1 道可判分题已作答")
    const submitBtn = container.querySelector<HTMLButtonElement>('[data-testid="quiz-mock-submit-btn"]')
    expect(submitBtn?.disabled).toBe(false)
    act(() => submitBtn!.click())
    expect(onSubmit).toHaveBeenCalledTimes(1)

    // Completed mixed mock: 1 conflicted + 1 correct -> quizAccuracy must be 100% (1/1), NOT 50% (1/2)
    const mixedCompleted: QuizSession = {
      ...mixedPending,
      status: "completed",
      correct_count: 1,
      score: 100,
      questions: [
        mixedPending.questions[0],
        { ...mixedPending.questions[1], answer: "B", explanation: "404 表示未找到。" },
      ],
      answers: {
        "0": {
          user_answer: "",
          is_correct: null,
          conflict_excluded: true,
          conflict_reason: "第 1 题题钥与原文冲突。",
          answered_at: "2026-12-29T00:00:00Z",
        },
        "1": {
          user_answer: "B",
          is_correct: true,
          answered_at: "2026-12-29T00:00:00Z",
        },
      },
    }
    expect(quizAccuracy(mixedCompleted)).toEqual({ correct: 1, total: 1, percent: 100 })
    act(() => {
      root.render(
        <QuizReader
          session={mixedCompleted}
          sources={[]}
          busy={false}
          collecting={false}
          onReference={vi.fn()}
          onGrade={vi.fn()}
          onCollect={vi.fn()}
          onSubmit={vi.fn()}
          onDelete={vi.fn()}
        />,
      )
    })
    expect(container.textContent).toContain("正确率 100%（1/1）")
  })

  it("renders a prominent non-dismissible warning banner when auto extraction is incomplete (P1-5)", () => {
    const incompleteSession: QuizSession = {
      ...makeSession("instant", false),
      id: "quiz-incomplete-p15",
      config: {
        incomplete_extraction: true,
        incomplete_reason: "已提取 7 题，但达到分批上限时仍有未提取题目（has_more=true），试卷不完整。",
        extracted_count: 7,
      },
    }
    act(() => {
      root.render(
        <QuizReader
          session={incompleteSession}
          sources={[]}
          busy={false}
          collecting={false}
          onReference={vi.fn()}
          onGrade={vi.fn()}
          onCollect={vi.fn()}
          onSubmit={vi.fn()}
          onDelete={vi.fn()}
        />,
      )
    })

    const banner = container.querySelector('[data-testid="quiz-incomplete-extraction-banner"]')
    expect(banner).not.toBeNull()
    expect(banner?.textContent).toContain("原卷提取未完整")
    expect(banner?.textContent).toContain("已提取 7 题")
    expect(banner?.querySelector("button")).toBeNull()
  })
})

describe.each([
  ["presentation", PresentationView, "ppt-generate-btn"],
  ["audio_overview", AudioOverviewView, "audio-generate-btn"],
  ["interactive_html", InteractiveHtmlView, "html-create-submit"],
  ["exam_paper", ExamPaperView, "exam-generate-btn"],
  ["report", CuratedReportView, "report-generate-btn"],
  ["mindmap", MindMapView, "mindmap-generate-btn"],
  ["flashcards", FlashcardDeckView, "flashcard-generate-btn"],
] as const)("%s selection", (kind, View, button) => {
  it("discards consent on pane switch and submits exactly the reviewed payload once", async () => {
    const start = vi.fn().mockResolvedValue(undefined)
    const render = (active: boolean) => act(async () => {
      root.render(<PaneActive.Provider value={active}><View notebookId="synthetic" notebookTitle="陶艺"
        focusMode="create" onStartForgeJob={start} /></PaneActive.Provider>)
    })
    await render(true)
    const row = container.querySelector('[data-testid="'+kind+'-outline-routing"]')!
    expect(row?.textContent).toContain("本地匹配")
    expect(container.querySelector(".sn-quiz-budget")?.textContent).not.toContain("20 万")
    const fill = (field: HTMLTextAreaElement, value: string) => act(() => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(field, value)
      field.dispatchEvent(new Event("input", { bubbles: true }))
    })
    const submit = container.querySelector<HTMLButtonElement>('[data-testid="'+button+'"]')!
    act(() => container.querySelectorAll<HTMLButtonElement>(".sn-quiz-budget button")[1].click())
    act(() => row.querySelector<HTMLButtonElement>('[role="combobox"]')!.click())
    act(() => Array.from(document.querySelectorAll<HTMLElement>('[role="option"]'))
      .find(el => el.textContent?.includes("Flash"))!.click())
    expect(submit.disabled).toBe(true)
    fill(row.querySelector("textarea")!, "釉色与先修")
    const prompt = container.querySelector<HTMLTextAreaElement>(".sn-custom-options textarea.sn-forge-textarea")!
    fill(prompt, "重点釉色")
    expect(mockReview).not.toHaveBeenCalled()
    const review = async () => {
      await act(async () => row.querySelector<HTMLButtonElement>("button:not([role])")!.click())
      expect(row.querySelector("pre")?.textContent).toBe(preview.request_body)
      act(() => row.querySelector("input")!.click())
      expect(submit.disabled).toBe(false)
    }
    const identity = vi.spyOn(cloudClient, "account")
    try {
      const user = { name: "demo", account_id: "same", workspace_id: "w", allow_web_search: 0 }
      identity.mockReturnValue({ ...user, account_generation: "1" })
      await render(true)
      await review()
      identity.mockReturnValue({ ...user, account_generation: "2" })
      act(() => { window.dispatchEvent(new Event("exam:identity")) })
      expect(row.querySelector("input")).toBeNull()
    } finally {
      identity.mockRestore()
    }
    await render(true)
    let finish!: (value: unknown) => void
    mockReview.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await act(async () => row.querySelector<HTMLButtonElement>("button:not([role])")!.click())
    fill(prompt, "改为窑炉")
    await act(async () => finish(preview))
    expect(row.querySelector("pre")).toBeNull()
    fill(prompt, "重点釉色")
    await review()
    act(() => selectModel("new", "new-revision"))
    expect(row.querySelector("input")).toBeNull()
    await review()
    await render(false)
    await render(true)
    expect(row.querySelector("input")).toBeNull()
    await review()
    await act(async () => submit.click())
    expect(mockConfirm).toHaveBeenCalledTimes(1)
    const lastReview = mockReview.mock.calls.at(-1)!
    expect(lastReview[2]).toBe(kind)
    expect(start.mock.calls[0][2]).toEqual({ ...lastReview[1], outline_confirmation: "once" })
    expect(start.mock.calls[0][2]).toMatchObject({ budget_tier: "extended", grounding_strategy: "llm_outline" })
    expect(submit.disabled).toBe(true)
  })
})

it("only labels the exam tiers after verified 1M coverage and clears them immediately on model change", async () => {
  vi.useFakeTimers()
  mockEstimateCoverage.mockResolvedValueOnce({
    source_count: 2, total_available_chars: 80, included_chars: 80,
    budget_tokens: 200_000, model_context_window: 1_000_000, coverage_ratio: 1,
    budget_note: "原文上限 200,000 tokens", per_source_coverage: [],
  })
  await act(async () => {
    root.render(<ExamPaperView notebookId="synthetic" notebookTitle="陶艺" focusMode="create" />)
  })
  const labels = () => Array.from(container.querySelectorAll(".sn-quiz-budget button"), el => el.textContent)
  expect(labels()).toEqual(["标准", "扩展"])
  await act(async () => { await vi.advanceTimersByTimeAsync(300) })
  expect(labels()).toEqual(["标准 · 20 万", "扩展 · 40 万"])
  act(() => selectModel("small", "new"))
  expect(labels()).toEqual(["标准", "扩展"])
  await act(async () => { await vi.advanceTimersByTimeAsync(300) })
  expect(labels()).toEqual(["标准", "扩展"])
  expect(container.querySelector('[data-testid="quiz-budget-effective"]')?.textContent).toContain("64,000")
})
