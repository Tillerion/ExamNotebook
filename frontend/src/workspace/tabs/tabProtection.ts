import { createContext, useContext, useLayoutEffect } from "react"
import { isActiveForgeJob, type ForgeJob, type ForgeJobKind } from "../forge/forgeApi"
import { closeTab, type NotebookTabsState, type WorkspaceCenterTab } from "./tabModel"

const toolByJob: Record<ForgeJobKind, string> = {
  quiz: "quiz", exam_paper: "exam-paper", exam_refine: "exam-paper",
  report: "report", flashcards: "flashcards", mindmap: "mindmap", mindmap_refine: "mindmap",
  interactive_html: "interactive-html", interactive_html_refine: "interactive-html",
  presentation: "slides", presentation_refine: "slides", audio_overview: "audio",
  study_book_outline: "study-book", study_book_compile_chapter: "study-book",
  study_book_compile_all: "study-book",
}

export function hasTabJob(tab: WorkspaceCenterTab, jobs: readonly ForgeJob[]) {
  return tab.kind === "studio" && jobs.some(job =>
    job.notebook_id === tab.notebookId && isActiveForgeJob(job)
    && toolByJob[job.kind] === tab.studioItemId
    && (job.target_asset_id || undefined) === tab.studioTargetId)
}

// Each mounted editor reports its own live state, even when browser storage fails.
export class TabWork {
  readonly active = new Set<symbol>()
  draft?: symbol
  get protected() { return !!this.draft || this.active.size > 0 }
  async submitting<T>(submit: () => Promise<T>) {
    const token = Symbol()
    const version = this.draft
    this.active.add(token)
    try {
      const job = await submit()
      if (job && this.draft === version) this.draft = undefined
      return job
    } finally { this.active.delete(token) }
  }
}

export const WorkContext = createContext<TabWork | null>(null)
export function useTabWork(active: boolean) {
  const work = useContext(WorkContext)
  useLayoutEffect(() => {
    if (!work || !active) return
    const token = Symbol()
    work.active.add(token)
    return () => { work.active.delete(token) }
  }, [active, work])
}

export const workKey = (tab: WorkspaceCenterTab) => JSON.stringify([tab.notebookId, tab.id])
export type Batch = "关闭其他" | "关闭右侧" | "关闭未固定"
type Guard = (tab: WorkspaceCenterTab) => boolean

export function protectPreviews(state: NotebookTabsState, keep: Guard) {
  let changed = false
  const tabs = state.tabs.map(tab => {
    if (!tab.preview || !keep(tab)) return tab
    changed = true
    return { ...tab, preview: false }
  })
  return changed ? { ...state, tabs } : state
}

export function batchTargets(state: NotebookTabsState, mode: Batch, anchor: string | null, keep: Guard) {
  const index = state.tabs.findIndex(t => t.id === anchor)
  if (mode !== "关闭未固定" && anchor && index < 0) return []
  return state.tabs.filter((tab, i) => tab.notebookId === state.notebookId && tab.closable
    && !tab.pinned && !keep(tab) && (mode === "关闭未固定" ||
      (mode === "关闭其他" ? tab.id !== anchor : i > index)))
}

// Re-evaluate the original scope against current ordering, pinning and live work.
export function closeApproved(state: NotebookTabsState, mode: Batch, anchor: string | null,
  approved: Set<string>, keep: Guard) {
  return batchTargets(state, mode, anchor, keep)
    .filter(tab => approved.has(tab.id))
    .reduce((next, tab) => closeTab(next, tab.id), state)
}
