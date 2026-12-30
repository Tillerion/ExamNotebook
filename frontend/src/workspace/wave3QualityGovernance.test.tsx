// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import * as forgeApi from "./forge/forgeApi"
import { PresentationView } from "./forge/PresentationView"
import { AudioOverviewView } from "./forge/AudioOverviewView"
import { ExamPaperView } from "./forge/ExamPaperView"
import { CuratedReportView } from "./forge/CuratedReportView"
import { FlashcardDeckView } from "./forge/FlashcardDeckView"
import { StudyBookView, clearStudyBookCaches } from "./forge/StudyBookView"

type Deferred<T> = {
  promise: Promise<T>
  resolve: (value: T) => void
  reject: (err: unknown) => void
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  let reject!: (err: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

let container: HTMLDivElement
let root: Root

beforeEach(() => {
  ;(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
  if (typeof window.matchMedia !== "function") {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    })
  }
  if (typeof globalThis.ResizeObserver === "undefined") {
    globalThis.ResizeObserver = class {
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver
  }
  container = document.createElement("div")
  document.body.appendChild(container)
  root = createRoot(container)
})

afterEach(() => {
  vi.restoreAllMocks()
  act(() => {
    root.unmount()
  })
  container.remove()
})

describe("Wave 3 · W3-01 Forge views never get stuck on loading skeleton when refreshNonce > 0 or silent refresh supersedes initial load", () => {
  it("PresentationView clears loading skeleton when mounted with refreshNonce > 0 and when silent refresh supersedes an in-flight load", async () => {
    const nb = `nb-w3-ppt-${Math.random().toString(36).slice(2)}`
    const d1 = createDeferred<forgeApi.PresentationItem[]>()
    const d2 = createDeferred<forgeApi.PresentationItem[]>()
    let callCount = 0
    const spy = vi.spyOn(forgeApi, "listPresentations").mockImplementation(() => {
      callCount += 1
      return callCount === 1 ? d1.promise : d2.promise
    })

    const sampleDeck: forgeApi.PresentationItem = {
      id: "deck-w3-1",
      notebook_id: nb,
      title: "Wave3 PPT Deck",
      revision: 1,
      theme: "clean_light",
      slides: [
        {
          index: 1,
          layout: "cover",
          title: "Slide 1 Rendered",
          subtitle: "",
          formula_latex: "",
          bullets: [],
          cards: [],
          metrics: [],
          visual_kind: "none",
          visual_code: "",
          speaker_notes: "",
          source_refs: [],
        },
      ],
      config: { output_mode: "full_deck" },
      meta: {},
      created_at: "2026-12-26T00:00:00Z",
      updated_at: "2026-12-26T00:00:00Z",
    } as unknown as forgeApi.PresentationItem

    // Mount with refreshNonce=3 (simulating a workspace that has already refreshed prior views)
    await act(async () => {
      root.render(
        <PresentationView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={3}
          focusAssetId="deck-w3-1"
          focusMode="view"
        />,
      )
    })

    // Must NOT trigger a duplicate mount fetch just because refreshNonce > 0
    expect(spy).toHaveBeenCalledTimes(1)

    // Now simulate refreshNonce ticking to 4 WHILE initial load d1 is still in flight
    await act(async () => {
      root.render(
        <PresentationView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={4}
          focusAssetId="deck-w3-1"
          focusMode="view"
        />,
      )
    })
    expect(spy).toHaveBeenCalledTimes(2)

    // Resolve both d1 (superseded) and d2 (silent refresh)
    await act(async () => {
      d1.resolve([sampleDeck])
      d2.resolve([sampleDeck])
      await Promise.resolve()
      await Promise.resolve()
    })

    // Loading skeleton must be gone and slide content must be rendered!
    expect(container.querySelector(".sn-skeleton-bar")).toBeNull()
    expect(container.textContent).toContain("Slide 1 Rendered")
  })

  it("ExamPaperView clears loading skeleton when mounted with refreshNonce > 0 and when silent refresh supersedes initial load", async () => {
    const nb = `nb-w3-exam-${Math.random().toString(36).slice(2)}`
    const d1 = createDeferred<forgeApi.ForgeAsset[]>()
    const d2 = createDeferred<forgeApi.ForgeAsset[]>()
    let callCount = 0
    const spy = vi.spyOn(forgeApi, "listExamPapers").mockImplementation(() => {
      callCount += 1
      return callCount === 1 ? d1.promise : d2.promise
    })

    const samplePaper = {
      id: "paper-w3-1",
      notebook_id: nb,
      title: "Wave3 Exam Paper",
      revision: 1,
      content: "# Wave3 Exam Content",
      answer_key: "",
      config: {},
      meta: {},
      created_at: "2026-12-26T00:00:00Z",
      updated_at: "2026-12-26T00:00:00Z",
    } as unknown as forgeApi.ForgeAsset

    await act(async () => {
      root.render(
        <ExamPaperView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={2}
          focusMode="create"
        />,
      )
    })
    expect(spy).toHaveBeenCalledTimes(1)

    // Silent refresh supersedes in-flight non-silent initial load
    await act(async () => {
      root.render(
        <ExamPaperView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={3}
          focusMode="create"
        />,
      )
    })
    expect(spy).toHaveBeenCalledTimes(2)

    await act(async () => {
      d1.resolve([samplePaper])
      d2.resolve([samplePaper])
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(container.querySelector(".sn-skeleton-bar")).toBeNull()
    expect(container.querySelector('[data-testid="exam-batch-open-btn"]')).not.toBeNull()
  })

  it("AudioOverviewView clears loading skeleton when mounted with refreshNonce > 0 and when silent refresh supersedes initial load", async () => {
    const nb = `nb-w3-audio-${Math.random().toString(36).slice(2)}`
    const d1 = createDeferred<forgeApi.AudioOverviewItem[]>()
    const d2 = createDeferred<forgeApi.AudioOverviewItem[]>()
    let callCount = 0
    const spy = vi.spyOn(forgeApi, "listAudioOverviews").mockImplementation(() => {
      callCount += 1
      return callCount === 1 ? d1.promise : d2.promise
    })
    vi.spyOn(forgeApi, "listTtsOptions").mockResolvedValue({
      models: [],
      default_key: "",
      edge_disabled_reason: null,
    } as unknown as forgeApi.TtsOptionsResponse)

    const sampleAudio = {
      id: "aud-w3-1",
      notebook_id: nb,
      title: "Wave3 Podcast Ready",
      status: "ready",
      duration_seconds: 90,
      audio_url: "",
      turns: [],
      script: [],
      config: {},
      meta: {},
      created_at: "2026-12-26T00:00:00Z",
    } as unknown as forgeApi.AudioOverviewItem

    await act(async () => {
      root.render(
        <AudioOverviewView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={5}
          focusAssetId="aud-w3-1"
          focusMode="view"
        />,
      )
    })
    expect(spy).toHaveBeenCalledTimes(1)

    await act(async () => {
      root.render(
        <AudioOverviewView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={6}
          focusAssetId="aud-w3-1"
          focusMode="view"
        />,
      )
    })
    expect(spy).toHaveBeenCalledTimes(2)

    await act(async () => {
      d1.resolve([sampleAudio])
      d2.resolve([sampleAudio])
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(container.querySelector(".sn-skeleton-bar")).toBeNull()
    expect(container.textContent).toContain("Wave3 Podcast Ready")
  })

  it("CuratedReportView does not fire redundant duplicate fetch on mount when refreshNonce > 0", async () => {
    const nb = `nb-w3-rep-${Math.random().toString(36).slice(2)}`
    const spy = vi.spyOn(forgeApi, "listReports").mockResolvedValue([])

    await act(async () => {
      root.render(
        <CuratedReportView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={4}
          focusMode="create"
        />,
      )
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(spy).toHaveBeenCalledTimes(1)
  })

  it("browses cards outside today's queue without scheduling a review until explicitly requested", async () => {
    const cards = ["欧姆定律", "串联电路"].map((front,i) => ({
      id: String(i), front, back: "合成答案", tags: ["知识点"+i], card_type: "basic",
      next_intervals: {}, updated_at: "v1", reps: 1,
    })) as unknown as forgeApi.FlashcardItem[]
    vi.spyOn(forgeApi,"fetchFlashcardDeck").mockResolvedValue({
      title: "合成闪卡", cards, due_queue: [], daily_new_limit: 20, reviewed_today: 0, due_count: 0, new_count: 0,
    })
    const post = vi.spyOn(forgeApi,"reviewFlashcard").mockResolvedValue(cards[0])
    const click = (id:string) => container.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)!.click()
    await act(async () => root.render(<FlashcardDeckView notebookId="browse-test" notebookTitle="电路" />))
    expect(container.textContent).toContain("今日计划 (0)")
    act(() => click("deck-browse"))
    expect(container.textContent).toContain("欧姆定律")
    act(() => click("flashcard-next-btn"))
    act(() => click("flashcard-reveal-btn"))
    expect(container.textContent).toContain("串联电路")
    expect(container.querySelector('[data-testid="flashcard-rate-1"]')).toBeNull()
    expect(post).not.toHaveBeenCalled()
    act(() => click("browse-score"))
    await act(async () => { click("flashcard-rate-3"); click("flashcard-rate-3") })
    expect(post).toHaveBeenCalledTimes(1)
  })

  it("FlashcardDeckView does not fire duplicate fetch on mount when refreshNonce > 0 and finishes loading cleanly (AUD-P2-01)", async () => {
    const nb = `nb-w3-fc-${Math.random().toString(36).slice(2)}`
    const d1 = createDeferred<forgeApi.FlashcardDeck>()
    const spy = vi.spyOn(forgeApi, "fetchFlashcardDeck").mockReturnValue(d1.promise)

    await act(async () => {
      root.render(
        <FlashcardDeckView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={5}
          focusMode="view"
        />,
      )
    })

    // Mounted with refreshNonce > 0 must fetch only ONCE
    expect(spy).toHaveBeenCalledTimes(1)

    await act(async () => {
      d1.resolve({
        title: "Wave3 Flashcards",
        cards: [],
        due_queue: [],
        daily_new_limit: 20,
        reviewed_today: 0,
        due_count: 0,
        new_count: 0,
      })
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(container.querySelector(".sn-skeleton-bar")).toBeNull()
    expect(container.textContent).not.toContain("加载闪卡")

    // Subsequent refreshNonce increment DOES trigger a silent refresh (total calls: 1 -> 2)
    spy.mockResolvedValue({
      title: "Wave3 Flashcards",
      cards: [],
      due_queue: [],
      daily_new_limit: 20,
      reviewed_today: 0,
      due_count: 0,
      new_count: 0,
    })
    await act(async () => {
      root.render(
        <FlashcardDeckView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={6}
          focusMode="view"
        />,
      )
      await Promise.resolve()
    })
    expect(spy).toHaveBeenCalledTimes(2)
  })

  it("StudyBookView does not fire duplicate fetch on mount when refreshNonce > 0 and preserves preferId/loading completion (AUD-P2-01)", async () => {
    clearStudyBookCaches()
    const nb = `nb-w3-book-${Math.random().toString(36).slice(2)}`
    const dList = createDeferred<forgeApi.BookSummaryItem[]>()
    const listSpy = vi.spyOn(forgeApi, "listStudyBooks").mockReturnValue(dList.promise)
    const detailSpy = vi.spyOn(forgeApi, "getStudyBook").mockResolvedValue({
      id: "book-w3-1",
      notebook_id: nb,
      title: "Wave3 Study Book",
      subtitle: "Sub",
      depth_preset: "standard",
      status: "active",
      config: { depth_preset: "standard", writing_style: "beginner_vivid" },
      meta: { editorial_version: 2 },
      source_ids: [],
      conversation_ids: [],
      revision: 1,
      chapters: [
        {
          id: "ch-1",
          book_id: "book-w3-1",
          chapter_index: 1,
          title: "Chapter One Ready",
          goal: "Goal",
          status: "ready",
          priority_flag: "focus",
          estimated_minutes: 5,
          key_concepts: [],
          error_message: "",
          compiled_model: "Mock",
          revision: 1,
          created_at: "2026-12-26T00:00:00Z",
          updated_at: "2026-12-26T00:00:00Z",
          blocks: [],
        },
      ],
      reader_state: {
        last_chapter_id: "ch-1",
        completed_chapters: [],
        chapter_doubts: {},
        quiz_answers: {},
        block_notes: {},
      },
      created_at: "2026-12-26T00:00:00Z",
      updated_at: "2026-12-26T00:00:00Z",
    } as unknown as forgeApi.BookDetailItem)

    await act(async () => {
      root.render(
        <StudyBookView
          notebookId={nb}
          notebookTitle="Wave3 Course"
          refreshNonce={4}
          focusMode="view"
        />,
      )
    })

    // Mounted with refreshNonce > 0 must call listStudyBooks only ONCE
    expect(listSpy).toHaveBeenCalledTimes(1)

    await act(async () => {
      dList.resolve([
        {
          id: "book-w3-1",
          notebook_id: nb,
          title: "Wave3 Study Book",
          subtitle: "Sub",
          depth_preset: "standard",
          status: "active",
          total_chapters: 1,
          ready_chapters: 1,
          skipped_chapters: 0,
          failed_chapters: 0,
          revision: 1,
          meta: { editorial_version: 2 },
          created_at: "2026-12-26T00:00:00Z",
          updated_at: "2026-12-26T00:00:00Z",
        },
      ])
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(detailSpy).toHaveBeenCalledTimes(1)
    expect(container.querySelector(".sn-skeleton-bar")).toBeNull()
    expect(container.textContent).toContain("Wave3 Study Book")
  })
})
