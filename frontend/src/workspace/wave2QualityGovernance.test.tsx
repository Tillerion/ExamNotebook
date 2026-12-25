// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  isInsideLocalPinchCanvas,
  isInsideLocalWheelZoomSurface,
} from "./useGlobalUiZoom"
import * as forgeApi from "./forge/forgeApi"
import { BookmarksView } from "./forge/BookmarksView"
import { CuratedReportView } from "./forge/CuratedReportView"
import { ExamPaperView } from "./forge/ExamPaperView"
import { PresentationView } from "./forge/PresentationView"
import { AudioOverviewView } from "./forge/AudioOverviewView"
import { InteractiveHtmlView } from "./forge/InteractiveHtmlView"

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

describe("Wave 2 · Cross-course async race & cache guards (W2-02)", () => {
  it("BookmarksView ignores stale course-A response after switching to course-B and syncs cache on delete", async () => {
    const nbA = `nb-bm-a-${Math.random().toString(36).slice(2)}`
    const nbB = `nb-bm-b-${Math.random().toString(36).slice(2)}`
    const defA = createDeferred<forgeApi.BookmarkItem[]>()
    const defB = createDeferred<forgeApi.BookmarkItem[]>()

    vi.spyOn(forgeApi, "listBookmarks").mockImplementation((nb) => {
      if (nb === nbA) return defA.promise
      return defB.promise
    })
    vi.spyOn(forgeApi, "deleteBookmark").mockResolvedValue(undefined as never)

    await act(async () => {
      root.render(<BookmarksView notebookId={nbA} notebookTitle="Course A" />)
    })

    // Rapid switch to Course B while Course A fetch is still in flight
    await act(async () => {
      root.render(<BookmarksView notebookId={nbB} notebookTitle="Course B" />)
    })

    // Course B resolves first
    await act(async () => {
      defB.resolve([
        {
          id: "bm-b-1",
          notebook_id: nbB,
          title: "Course B Bookmark",
          excerpt: "B excerpt",
          note: "",
          source_id: null,
          source_title: "",
          page_number: null,
          conversation_id: null,
          message_id: null,
          tags: [],
          created_at: "2026-12-25T00:00:00Z",
        },
      ])
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Course B Bookmark")

    // Stale Course A resolves late — MUST NOT overwrite Course B
    await act(async () => {
      defA.resolve([
        {
          id: "bm-a-1",
          notebook_id: nbA,
          title: "Stale Course A Bookmark",
          excerpt: "A excerpt",
          note: "",
          source_id: null,
          source_title: "",
          page_number: null,
          conversation_id: null,
          message_id: null,
          tags: [],
          created_at: "2026-12-25T00:00:00Z",
        },
      ])
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Course B Bookmark")
    expect(container.textContent).not.toContain("Stale Course A Bookmark")

    // Delete Course B bookmark and verify cache is updated on remount
    const deleteBtn = container.querySelector<HTMLButtonElement>('button[title="移除收藏"]')
    expect(deleteBtn).not.toBeNull()
    await act(async () => {
      deleteBtn!.click()
      await Promise.resolve()
    })
    expect(container.textContent).not.toContain("Course B Bookmark")

    // Remount with a pending refresh — cache must not flash back the deleted item
    const defB2 = createDeferred<forgeApi.BookmarkItem[]>()
    vi.spyOn(forgeApi, "listBookmarks").mockReturnValue(defB2.promise)
    act(() => {
      root.unmount()
    })
    root = createRoot(container)
    await act(async () => {
      root.render(<BookmarksView notebookId={nbB} notebookTitle="Course B" />)
    })
    expect(container.textContent).not.toContain("Course B Bookmark")
  })

  it("CuratedReportView ignores stale course-A response after switching to course-B", async () => {
    const nbA = `nb-rep-a-${Math.random().toString(36).slice(2)}`
    const nbB = `nb-rep-b-${Math.random().toString(36).slice(2)}`
    const defA = createDeferred<forgeApi.ForgeAsset[]>()
    const defB = createDeferred<forgeApi.ForgeAsset[]>()

    vi.spyOn(forgeApi, "listReports").mockImplementation((nb) =>
      nb === nbA ? defA.promise : defB.promise,
    )

    await act(async () => {
      root.render(<CuratedReportView notebookId={nbA} notebookTitle="Course A" />)
    })
    await act(async () => {
      root.render(<CuratedReportView notebookId={nbB} notebookTitle="Course B" />)
    })

    await act(async () => {
      defB.resolve([
        {
          id: "rep-b-1",
          notebook_id: nbB,
          kind: "report",
          title: "Report B Unique",
          content: "Body B",
          revision: 1,
          config: {},
          meta: {},
          created_at: "2026-12-25T00:00:00Z",
          updated_at: "2026-12-25T00:00:00Z",
        } as unknown as forgeApi.ForgeAsset,
      ])
      await Promise.resolve()
    })
    expect(container.textContent).toContain("Report B Unique")

    await act(async () => {
      defA.resolve([
        {
          id: "rep-a-1",
          notebook_id: nbA,
          kind: "report",
          title: "Stale Report A",
          content: "Body A",
          revision: 1,
          config: {},
          meta: {},
          created_at: "2026-12-25T00:00:00Z",
          updated_at: "2026-12-25T00:00:00Z",
        } as unknown as forgeApi.ForgeAsset,
      ])
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Report B Unique")
    expect(container.textContent).not.toContain("Stale Report A")
  })

  it("ExamPaperView ignores stale course-A response after switching to course-B", async () => {
    const nbA = `nb-exam-a-${Math.random().toString(36).slice(2)}`
    const nbB = `nb-exam-b-${Math.random().toString(36).slice(2)}`
    const defA = createDeferred<forgeApi.ForgeAsset[]>()
    const defB = createDeferred<forgeApi.ForgeAsset[]>()

    vi.spyOn(forgeApi, "listExamPapers").mockImplementation((nb) =>
      nb === nbA ? defA.promise : defB.promise,
    )

    await act(async () => {
      root.render(<ExamPaperView notebookId={nbA} notebookTitle="Course A" />)
    })
    await act(async () => {
      root.render(<ExamPaperView notebookId={nbB} notebookTitle="Course B" />)
    })

    await act(async () => {
      defB.resolve([
        {
          id: "paper-b-1",
          notebook_id: nbB,
          title: "Exam Paper B",
          revision: 1,
          content: "# Exam B",
          answer_key: "",
          config: {},
          meta: {},
          created_at: "2026-12-25T00:00:00Z",
          updated_at: "2026-12-25T00:00:00Z",
        } as unknown as forgeApi.ForgeAsset,
      ])
      await Promise.resolve()
    })
    expect(container.textContent).toContain("Exam Paper B")

    await act(async () => {
      defA.resolve([
        {
          id: "paper-a-1",
          notebook_id: nbA,
          title: "Stale Exam Paper A",
          revision: 1,
          content: "# Exam A",
          answer_key: "",
          config: {},
          meta: {},
          created_at: "2026-12-25T00:00:00Z",
          updated_at: "2026-12-25T00:00:00Z",
        } as unknown as forgeApi.ForgeAsset,
      ])
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Exam Paper B")
    expect(container.textContent).not.toContain("Stale Exam Paper A")
  })

  it("AudioOverviewView ignores stale course-A response after switching to course-B", async () => {
    const nbA = `nb-aud-a-${Math.random().toString(36).slice(2)}`
    const nbB = `nb-aud-b-${Math.random().toString(36).slice(2)}`
    const defA = createDeferred<forgeApi.AudioOverviewItem[]>()
    const defB = createDeferred<forgeApi.AudioOverviewItem[]>()

    vi.spyOn(forgeApi, "listAudioOverviews").mockImplementation((nb) =>
      nb === nbA ? defA.promise : defB.promise,
    )
    vi.spyOn(forgeApi, "listTtsOptions").mockResolvedValue({
      models: [],
      default_key: "",
      edge_disabled_reason: null,
    } as unknown as forgeApi.TtsOptionsResponse)

    await act(async () => {
      root.render(<AudioOverviewView notebookId={nbA} notebookTitle="Course A" />)
    })
    await act(async () => {
      root.render(<AudioOverviewView notebookId={nbB} notebookTitle="Course B" />)
    })

    await act(async () => {
      defB.resolve([
        {
          id: "aud-b-1",
          notebook_id: nbB,
          title: "Podcast B Unique",
          status: "ready",
          duration_seconds: 60,
          audio_url: "",
          turns: [],
          script: [],
          config: {},
          meta: {},
          created_at: "2026-12-25T00:00:00Z",
        } as unknown as forgeApi.AudioOverviewItem,
      ])
      await Promise.resolve()
    })
    expect(container.textContent).toContain("Podcast B Unique")

    await act(async () => {
      defA.resolve([
        {
          id: "aud-a-1",
          notebook_id: nbA,
          title: "Stale Podcast A",
          status: "ready",
          duration_seconds: 60,
          audio_url: "",
          turns: [],
          script: [],
          config: {},
          meta: {},
          created_at: "2026-12-25T00:00:00Z",
        } as unknown as forgeApi.AudioOverviewItem,
      ])
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Podcast B Unique")
    expect(container.textContent).not.toContain("Stale Podcast A")
  })

  it("PresentationView ignores stale course-A response after switching to course-B", async () => {
    const nbA = `nb-ppt-a-${Math.random().toString(36).slice(2)}`
    const nbB = `nb-ppt-b-${Math.random().toString(36).slice(2)}`
    const defA = createDeferred<forgeApi.PresentationItem[]>()
    const defB = createDeferred<forgeApi.PresentationItem[]>()

    vi.spyOn(forgeApi, "listPresentations").mockImplementation((nb) =>
      nb === nbA ? defA.promise : defB.promise,
    )

    await act(async () => {
      root.render(<PresentationView notebookId={nbA} notebookTitle="Course A" />)
    })
    await act(async () => {
      root.render(<PresentationView notebookId={nbB} notebookTitle="Course B" />)
    })

    const makeDeck = (id: string, notebookId: string, title: string) =>
      ({
        id,
        notebook_id: notebookId,
        title,
        revision: 1,
        theme: "clean_light",
        slides: [
          {
            index: 1,
            layout: "title_cover",
            title,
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
        created_at: "2026-12-25T00:00:00Z",
        updated_at: "2026-12-25T00:00:00Z",
      }) as unknown as forgeApi.PresentationItem

    await act(async () => {
      defB.resolve([makeDeck("deck-b-1", nbB, "Deck B Unique")])
      await Promise.resolve()
    })
    expect(container.textContent).toContain("Deck B Unique")

    await act(async () => {
      defA.resolve([makeDeck("deck-a-1", nbA, "Stale Deck A")])
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Deck B Unique")
    expect(container.textContent).not.toContain("Stale Deck A")
  })

  it("InteractiveHtmlView ignores stale loadArtifactDetail response when focusAssetId switches rapidly (AUD-P1-02)", async () => {
    const nb = `nb-html-race-${Math.random().toString(36).slice(2)}`
    const d1 = createDeferred<Awaited<ReturnType<typeof forgeApi.getInteractiveHtmlArtifact>>>()
    const d2 = createDeferred<Awaited<ReturnType<typeof forgeApi.getInteractiveHtmlArtifact>>>()
    const onTargetTitle = vi.fn()

    const makeArtifact = (id: string, title: string) =>
      ({
        id,
        notebook_id: nb,
        title,
        current_revision: 1,
        versions: [{ id: `${id}-v1`, revision: 1, summary: "v1", created_at: "2026-12-26T00:00:00Z" }],
        current_html: `<div>${title}</div>`,
        libs_inlined: [],
        verification: {},
        config: {},
        meta: {},
        created_at: "2026-12-26T00:00:00Z",
        updated_at: "2026-12-26T00:00:00Z",
      }) as unknown as Awaited<ReturnType<typeof forgeApi.getInteractiveHtmlArtifact>>

    vi.spyOn(forgeApi, "listInteractiveHtmlArtifacts").mockResolvedValue([
      makeArtifact("html-1", "Artifact ONE (Stale)"),
      makeArtifact("html-2", "Artifact TWO (Current)"),
    ] as unknown as Awaited<ReturnType<typeof forgeApi.listInteractiveHtmlArtifacts>>)

    vi.spyOn(forgeApi, "getInteractiveHtmlArtifact").mockImplementation((_nb, artifactId) => {
      if (artifactId === "html-1") return d1.promise
      return d2.promise
    })

    // First focus html-1 (detail request d1 stays in flight)
    await act(async () => {
      root.render(
        <InteractiveHtmlView
          notebookId={nb}
          notebookTitle="Course HTML"
          focusAssetId="html-1"
          focusMode="view"
          onTargetTitle={onTargetTitle}
        />,
      )
      await Promise.resolve()
    })

    // Rapidly switch focus to html-2 before d1 resolves
    await act(async () => {
      root.render(
        <InteractiveHtmlView
          notebookId={nb}
          notebookTitle="Course HTML"
          focusAssetId="html-2"
          focusMode="view"
          onTargetTitle={onTargetTitle}
        />,
      )
      await Promise.resolve()
    })

    // html-2 resolves first
    await act(async () => {
      d2.resolve(makeArtifact("html-2", "Artifact TWO (Current)"))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(container.textContent).toContain("Artifact TWO (Current)")

    // Stale html-1 resolves late — MUST NOT overwrite activeArtifact or title
    await act(async () => {
      d1.resolve(makeArtifact("html-1", "Artifact ONE (Stale)"))
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Artifact TWO (Current)")
    expect(container.textContent).not.toContain("Artifact ONE (Stale)")
    expect(onTargetTitle).toHaveBeenLastCalledWith("Artifact TWO (Current)")
  })
})

describe("Wave 2 · Keyboard shortcut / IME / modal / split-pane guards (W2-05)", () => {
  it("PresentationView ignores ArrowRight/Space from contenteditable, IME composing, modifiers, or open dialog", async () => {
    const nb = `nb-ppt-kbd-${Math.random().toString(36).slice(2)}`
    vi.spyOn(forgeApi, "listPresentations").mockResolvedValue([
      {
        id: "deck-1",
        notebook_id: nb,
        title: "Test Deck",
        revision: 1,
        theme: "clean_light",
        slides: [
          {
            index: 1,
            layout: "title_cover",
            title: "Slide One Title",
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
          {
            index: 2,
            layout: "bullets",
            title: "Slide Two Title",
            subtitle: "",
            formula_latex: "",
            bullets: ["Second point"],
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
        created_at: "2026-12-25T00:00:00Z",
        updated_at: "2026-12-25T00:00:00Z",
      } as unknown as forgeApi.PresentationItem,
    ])

    await act(async () => {
      root.render(
        <div>
          <div contentEditable suppressContentEditableWarning data-testid="other-pane-editor">
            Editor
          </div>
          <PresentationView notebookId={nb} notebookTitle="Course PPT" />
        </div>,
      )
      await Promise.resolve()
    })

    expect(container.textContent).toContain("Slide One Title")

    // 1. Keydown inside contenteditable (e.g., CodeMirror in split pane) must NOT flip slide
    const editor = container.querySelector<HTMLElement>('[data-testid="other-pane-editor"]')!
    await act(async () => {
      editor.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true }))
      editor.dispatchEvent(new KeyboardEvent("keydown", { key: " ", bubbles: true, cancelable: true }))
    })
    expect(container.textContent).toContain("Slide One Title")

    // 2. IME composing or Ctrl+ArrowRight on body must NOT flip slide
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", isComposing: true, cancelable: true }))
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", ctrlKey: true, cancelable: true }))
    })
    expect(container.textContent).toContain("Slide One Title")

    // 3. Open dialog must block slide turn
    const dlg = document.createElement("div")
    dlg.setAttribute("role", "dialog")
    document.body.appendChild(dlg)
    await act(async () => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true }))
    })
    expect(container.textContent).toContain("Slide One Title")
    dlg.remove()

    // 4. Plain ArrowRight on body advances to slide 2
    await act(async () => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true }))
    })
    expect(container.textContent).toContain("Slide Two Title")
  })

  it("InteractiveHtmlView blocks F shortcut during IME composition or open dialog, and Escape prevents default in fullscreen", async () => {
    const nb = `nb-html-kbd-${Math.random().toString(36).slice(2)}`
    const artifact = {
      id: "html-1",
      notebook_id: nb,
      title: "Interactive Lab",
      current_revision: 1,
      versions: [{ revision: 1, summary: "v1", created_at: "2026-12-25T00:00:00Z" }],
      html_code: "<div>Lab</div>",
      preview_url: "",
      config: {},
      meta: {},
      created_at: "2026-12-25T00:00:00Z",
      updated_at: "2026-12-25T00:00:00Z",
    } as unknown as Awaited<ReturnType<typeof forgeApi.getInteractiveHtmlArtifact>>

    vi.spyOn(forgeApi, "listInteractiveHtmlArtifacts").mockResolvedValue([
      artifact as unknown as Awaited<ReturnType<typeof forgeApi.listInteractiveHtmlArtifacts>>[number],
    ])
    vi.spyOn(forgeApi, "getInteractiveHtmlArtifact").mockResolvedValue(artifact)

    await act(async () => {
      root.render(<InteractiveHtmlView notebookId={nb} notebookTitle="Course HTML" />)
      await Promise.resolve()
      await Promise.resolve()
    })

    const viewEl = container.querySelector(".sn-html-view")
    expect(viewEl).not.toBeNull()
    expect(viewEl!.classList.contains("is-fullscreen")).toBe(false)

    // IME composing must NOT toggle fullscreen
    await act(async () => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "f", isComposing: true, bubbles: true, cancelable: true }))
    })
    expect(viewEl!.classList.contains("is-fullscreen")).toBe(false)

    // Open dialog must NOT toggle fullscreen
    const dlg = document.createElement("div")
    dlg.setAttribute("role", "dialog")
    document.body.appendChild(dlg)
    await act(async () => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "f", bubbles: true, cancelable: true }))
    })
    expect(viewEl!.classList.contains("is-fullscreen")).toBe(false)
    dlg.remove()

    // Normal F toggles fullscreen on
    await act(async () => {
      document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "f", bubbles: true, cancelable: true }))
    })
    expect(viewEl!.classList.contains("is-fullscreen")).toBe(true)

    // Escape exits fullscreen and marks event defaultPrevented
    const esc = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true })
    await act(async () => {
      window.dispatchEvent(esc)
    })
    expect(esc.defaultPrevented).toBe(true)
    expect(viewEl!.classList.contains("is-fullscreen")).toBe(false)
  })

  it("useGlobalUiZoom recognizes ConceptGraphCanvas (.sn-kg-viewport) and .sn-html-view.is-fullscreen", () => {
    const kg = document.createElement("div")
    kg.className = "sn-kg-viewport"
    const kgChild = document.createElement("span")
    kg.appendChild(kgChild)
    document.body.appendChild(kg)
    expect(isInsideLocalWheelZoomSurface(kgChild)).toBe(true)
    kg.remove()

    const htmlFs = document.createElement("div")
    htmlFs.className = "sn-html-view is-fullscreen"
    const htmlChild = document.createElement("div")
    htmlFs.appendChild(htmlChild)
    document.body.appendChild(htmlFs)
    expect(isInsideLocalPinchCanvas(htmlChild)).toBe(true)
    htmlFs.remove()
  })
})

describe("Wave 2 · CSS [hidden] protection & previously undefined classes (W2-03 / W2-04)", () => {
  it("defines global .sn-workspace [hidden] protection and all recovered utility classes", async () => {
    const load = (specifier: string) => import(/* @vite-ignore */ specifier)
    const { readFileSync } = (await load("node:fs")) as {
      readFileSync: (path: string, encoding: "utf-8") => string
    }
    const { resolve } = (await load("node:path")) as {
      resolve: (...parts: string[]) => string
    }
    const { cwd } = (await load("node:process")) as { cwd: () => string }
    const base = resolve(cwd(), "src", "workspace")
    const wsCss = readFileSync(resolve(base, "workspace.css"), "utf-8")
    const journalCss = readFileSync(resolve(base, "journal", "journal.css"), "utf-8")
    const forgeCss = readFileSync(resolve(base, "forge", "forge.css"), "utf-8")

    expect(wsCss).toMatch(/\.sn-workspace\s+\[hidden\]\s*\{[^}]*display:\s*none\s*!important/)
    expect(wsCss).toContain(".sn-workspace .sn-btn-danger")
    expect(wsCss).toContain(".sn-workspace .sn-btn-outline")
    expect(journalCss).toContain(".sn-journal-inline-error")
    expect(forgeCss).toContain(".sn-forge-notice")
    expect(forgeCss).toContain(".sn-reader-status")
    expect(forgeCss).toContain(".sn-forge-choice-hint")
  })
})
