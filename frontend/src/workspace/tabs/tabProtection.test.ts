import { describe, expect, it } from "vitest"
import { batchTargets, closeApproved, hasTabJob, protectPreviews, TabWork, workKey } from "./tabProtection"
import { createEmptyNotebookTabs, openEphemeralTab, studioTabId, type WorkspaceCenterTab } from "./tabModel"
import type { ForgeJob } from "../forge/forgeApi"

const create = (asset?: string): WorkspaceCenterTab => ({
  id: studioTabId("exam-paper", asset), notebookId: "a", kind: "studio", studioItemId: "exam-paper",
  studioKind: "exam-paper", studioTargetId: asset, title: "试卷", pinned: false, closable: true,
})
const job = { notebook_id: "a", kind: "exam_paper", state: "generating" } as ForgeJob
const form = create(), paper = create("p")
const keep = (t: WorkspaceCenterTab) => hasTabJob(t, [job])

describe("标签工作保护", () => {
  it("只匹配本课程、本工具及对应的创建或修订页", () => {
    expect(keep(form)).toBe(true)
    expect(keep(paper)).toBe(false)
    expect(keep({ ...form, notebookId: "b" })).toBe(false)
    expect(workKey(form)).not.toEqual(workKey({ ...form, notebookId: "b" }))
    expect(hasTabJob(form, [{ ...job, kind: "quiz" }])).toBe(false)
    expect(hasTabJob(form, [{ ...job, state: "completed" }])).toBe(false)
    expect(hasTabJob(paper, [{ ...job, kind: "exam_refine", target_asset_id: "p" }])).toBe(true)
  })
  it("保护中的临时页不被后续预览替换，完成后干净页可替换", () => {
    const state = openEphemeralTab(createEmptyNotebookTabs("a"), form)
    expect(openEphemeralTab(protectPreviews(state, keep), paper).tabs).toHaveLength(2)
    expect(openEphemeralTab(protectPreviews(state, () => false), paper).tabs).toHaveLength(1)
  })
  for (const mode of ["关闭未固定", "关闭右侧", "关闭其他"] as const) {
    it(mode + "确认后复核任务、固定、顺序和新开标签，保留分屏", () => {
      const first = create("left"), last = create("last")
      const state = { ...createEmptyNotebookTabs("a"), tabs: [first, form, paper, last], activeTabId: first.id }
      state.split = { paneTabIds: [first.id, form.id], activePane: 0, direction: "horizontal", ratio: .5 }
      const ids = new Set(batchTargets(state, mode, first.id, () => false).map(t => t.id))
      const fresh = create("new")
      const next = closeApproved({ ...state, tabs: [
        { ...first, pinned: true }, form, { ...paper, pinned: true }, last, fresh,
      ] }, mode, first.id, ids, keep)
      expect(next.tabs.map(t => t.id)).toEqual([first.id, form.id, paper.id, fresh.id])
      expect(next.split).toEqual(state.split)
      if (mode === "关闭右侧")
        expect(closeApproved({ ...state, tabs: [last, first, form, paper] }, mode, first.id, ids, keep)
          .tabs[0]).toBe(last)
    })
  }
  it("提交中与失败保稿，旧请求成功不能清掉新草稿", async () => {
    const work = new TabWork()
    work.draft = Symbol()
    await expect(work.submitting(async () => { throw Error("500") })).rejects.toThrow("500")
    expect(work.protected).toBe(true)
    const pending = work.submitting(async () => job)
    expect(work.active.size).toBe(1)
    work.draft = Symbol()
    await pending
    expect(work.protected).toBe(true)
    await work.submitting(async () => job)
    expect(work.protected).toBe(false)
  })
})
