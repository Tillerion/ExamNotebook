import { describe, expect, test } from "vitest"
import type { WorkspaceTabDrop } from "./tabInteractionContracts"
import {
  closeTab,
  conversationTabId,
  createEmptyNotebookTabs,
  extractPinnedTabRefs,
  focusTab,
  hydratePinnedTabsForNotebook,
  moveTabByDirection,
  openEphemeralTab,
  pinOrOpenPinnedTab,
  readOnlyNoteTabId,
  reorderTab,
  sanitizePersistedPinnedTabs,
  sourceTabId,
  type WorkspaceCenterTabInput,
} from "./tabModel"
import {
  applySplitDropIntent,
  clampSplitRatio,
  commitEnterSplitWithSelection,
  commitReplaceSplitPaneWithSelection,
  enterSplitMode,
  exitSplitMode,
  focusSplitPane,
  replaceSplitPaneTab,
  resolveSplitLayout,
  setSplitDirection,
  setSplitRatio,
  swapSplitPanes,
  toggleSplitDirection,
} from "./splitModel"

function makeSource(
  id: string,
  title: string,
  notebookId = "nb-1",
): WorkspaceCenterTabInput {
  return {
    id: sourceTabId(id),
    kind: "source",
    notebookId,
    sourceId: id,
    sourceKind: "pdf",
    title,
    closable: true,
  }
}

function makeNotes(notebookId = "nb-1"): WorkspaceCenterTabInput {
  return {
    id: "notes",
    kind: "notes",
    notebookId,
    title: "笔记",
    closable: true,
  }
}

function makeReadOnlyNote(
  noteId: string,
  title: string,
  notebookId = "nb-1",
): WorkspaceCenterTabInput {
  return {
    id: readOnlyNoteTabId(noteId),
    kind: "note-readonly",
    notebookId,
    noteId,
    title,
    closable: true,
  }
}

function makeConv(
  id: string,
  title: string,
  notebookId = "nb-1",
): WorkspaceCenterTabInput {
  return {
    id: conversationTabId(id),
    kind: "conversation",
    notebookId,
    conversationId: id,
    title,
    closable: true,
  }
}

describe("tab reordering and persisted v1 pinned order", () => {
  test("reordering only changes tab array order while preserving activeTabId and split state", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, makeSource("s1", "讲义1.pdf"))
    state = openEphemeralTab(state, makeSource("s2", "临时.pdf"))
    state = pinOrOpenPinnedTab(state, makeNotes())
    state = pinOrOpenPinnedTab(state, makeConv("c1", "会话1"))
    state = focusTab(state, "notes")

    state = moveTabByDirection(state, "notes", "left")
    expect(state.tabs.map((t) => t.id)).toEqual([
      "source:s1",
      "notes",
      "source:s2",
      "conv:c1",
    ])
    expect(state.activeTabId).toBe("notes")

    // Moving past bounds is a no-op
    expect(moveTabByDirection(state, "source:s1", "left")).toBe(state)
    expect(moveTabByDirection(state, "conv:c1", "right")).toBe(state)

    // Drag reorder before/after preserves activeTabId and updates pinned persistence order
    state = reorderTab(state, {
      tabId: "conv:c1",
      targetTabId: "source:s1",
      placement: "before",
    })
    expect(state.tabs.map((t) => t.id)).toEqual([
      "conv:c1",
      "source:s1",
      "notes",
      "source:s2",
    ])
    expect(state.activeTabId).toBe("notes")

    const refs = extractPinnedTabRefs(state.tabs)
    expect(refs).toEqual([
      { kind: "conversation", conversationId: "c1" },
      { kind: "source", sourceId: "s1" },
      { kind: "notes" },
    ])

    const hydrated = hydratePinnedTabsForNotebook({
      notebookId: "nb-1",
      notebookArchived: false,
      refs,
      studioItems: [],
    })
    expect(hydrated.tabs.map((t) => t.id)).toEqual([
      "conv:c1",
      "source:s1",
      "notes",
    ])
    expect(hydrated.split).toBeNull()
  })

  test("persists and sanitizes read-only saved note pinned refs in v1 format", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, makeReadOnlyNote("n1", "第一章笔记"))
    const refs = extractPinnedTabRefs(state.tabs)
    expect(refs).toEqual([{ kind: "note-readonly", noteId: "n1" }])

    const sanitized = sanitizePersistedPinnedTabs({
      "nb-1": [
        { kind: "note-readonly", noteId: "n1" },
        { kind: "note-readonly", noteId: "" },
      ],
    })
    expect(sanitized).toEqual({
      "nb-1": [{ kind: "note-readonly", noteId: "n1" }],
    })

    const hydrated = hydratePinnedTabsForNotebook({
      notebookId: "nb-1",
      notebookArchived: false,
      refs,
      studioItems: [],
    })
    expect(hydrated.tabs[0]?.id).toBe("note:n1")
    expect(hydrated.tabs[0]?.kind).toBe("note-readonly")
  })
})

describe("split view state machine and ephemeral protection", () => {
  test("enters split at 50:50, swaps panes carrying focus, toggles direction, and exits to last focused pane", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, makeSource("s1", "教材.pdf"))
    state = openEphemeralTab(state, makeNotes())

    state = enterSplitMode(state, {
      anchorTabId: "source:s1",
      otherTabId: "notes",
      direction: "horizontal",
      activePane: 1,
    })
    expect(state.split).toEqual({
      paneTabIds: ["source:s1", "notes"],
      activePane: 1,
      direction: "horizontal",
      ratio: 0.5,
    })
    expect(state.activeTabId).toBe("notes")

    // Swapping panes carries focus with the focused content
    state = swapSplitPanes(state)
    expect(state.split).toEqual({
      paneTabIds: ["notes", "source:s1"],
      activePane: 0,
      direction: "horizontal",
      ratio: 0.5,
    })
    expect(state.activeTabId).toBe("notes")

    // Focus other pane updates activePane & activeTabId without altering pane assignments
    state = focusSplitPane(state, 1)
    expect(state.split?.activePane).toBe(1)
    expect(state.activeTabId).toBe("source:s1")

    // Toggle direction preserves panes and ratio
    state = setSplitRatio(state, 0.62)
    state = toggleSplitDirection(state)
    expect(state.split?.direction).toBe("vertical")
    expect(state.split?.ratio).toBe(0.62)

    // Exit split focuses last active pane and keeps all open tabs
    state = exitSplitMode(state)
    expect(state.split).toBeNull()
    expect(state.activeTabId).toBe("source:s1")
    expect(state.tabs.map((t) => t.id)).toEqual(["source:s1", "notes"])
  })

  test("protects opposite-pane ephemeral slot, reuses non-displayed MRU ephemeral, and converges after exiting split", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = openEphemeralTab(state, makeSource("s1", "一.pdf"))
    state = openEphemeralTab(state, makeNotes())
    state = enterSplitMode(state, {
      anchorTabId: "source:s1",
      otherTabId: "notes",
      direction: "horizontal",
      activePane: 1,
    })

    // Pane 0 shows ephemeral s1; Pane 1 (focused) shows ephemeral notes.
    // Opening s2 in focused Pane 1 opens an EXTRA ephemeral source tab without touching s1 on Pane 0!
    state = openEphemeralTab(state, makeSource("s2", "二.pdf"))
    expect(state.split?.paneTabIds).toEqual(["source:s1", "source:s2"])
    expect(state.split?.activePane).toBe(1)
    expect(state.tabs.filter((t) => t.kind === "source" && !t.pinned).map((t) => t.id)).toEqual([
      "source:s1",
      "source:s2",
    ])

    // Opening s3 in focused Pane 1 replaces s2 in Pane 1 (priority 1) while keeping s1 on Pane 0
    state = openEphemeralTab(state, makeSource("s3", "三.pdf"))
    expect(state.split?.paneTabIds).toEqual(["source:s1", "source:s3"])
    expect(state.tabs.filter((t) => t.kind === "source" && !t.pinned).map((t) => t.id)).toEqual([
      "source:s1",
      "source:s3",
    ])

    // Selecting a tab already displayed in the OTHER pane focuses that pane instead of duplicating
    state = openEphemeralTab(state, makeSource("s1", "一.pdf"))
    expect(state.split?.paneTabIds).toEqual(["source:s1", "source:s3"])
    expect(state.split?.activePane).toBe(0)
    expect(state.activeTabId).toBe("source:s1")

    // Focusing an open background tab (notes) replaces the focused pane (0) without touching Pane 1 (s3)
    state = focusTab(state, "notes")
    expect(state.split?.paneTabIds).toEqual(["notes", "source:s3"])
    expect(state.split?.activePane).toBe(0)

    // Pin Pane 0 (notes). Now Pane 0 is pinned notes, Pane 1 is ephemeral s3, and s1 is ephemeral in background.
    // Focus Pane 0 and open s4: priority 2 reuses background ephemeral s1 without touching Pane 1 (s3)!
    state = pinOrOpenPinnedTab(state, makeNotes())
    state = focusSplitPane(state, 0)
    state = openEphemeralTab(state, makeSource("s4", "四.pdf"))
    expect(state.split?.paneTabIds).toEqual(["source:s4", "source:s3"])
    expect(state.tabs.filter((t) => t.kind === "source" && !t.pinned).map((t) => t.id)).toEqual([
      "source:s4",
      "source:s3",
    ])

    // Exit split -> both s4 and s3 remain selectable in the tabbar; next single-mode open converges them to s5!
    state = exitSplitMode(state)
    expect(state.split).toBeNull()
    expect(state.tabs.filter((t) => t.kind === "source" && !t.pinned).map((t) => t.id)).toEqual([
      "source:s4",
      "source:s3",
    ])

    state = openEphemeralTab(state, makeSource("s5", "五.pdf"))
    expect(state.tabs.filter((t) => t.kind === "source" && !t.pinned).map((t) => t.id)).toEqual([
      "source:s5",
    ])
    expect(state.activeTabId).toBe("source:s5")
  })

  test("closing one split pane returns surviving pane to single mode while preserving other tabs", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, makeSource("s1", "甲.pdf"))
    state = pinOrOpenPinnedTab(state, makeConv("c1", "背景会话"))
    state = pinOrOpenPinnedTab(state, makeReadOnlyNote("n1", "对照笔记"))
    state = enterSplitMode(state, {
      anchorTabId: "source:s1",
      otherTabId: "note:n1",
      direction: "horizontal",
      activePane: 0,
    })

    // Closing a background tab keeps split active
    state = closeTab(state, "conv:c1")
    expect(state.split).not.toBeNull()
    expect(state.split?.paneTabIds).toEqual(["source:s1", "note:n1"])

    // Closing active pane 0 returns surviving pane 1 (note:n1) to single mode
    state = closeTab(state, "source:s1")
    expect(state.split).toBeNull()
    expect(state.activeTabId).toBe("note:n1")
    expect(state.tabs.map((t) => t.id)).toEqual(["note:n1"])
  })

  test("resolves layout fallbacks and min bounds from available size and uiScale", () => {
    // Wide desktop supports horizontal split
    const wide = resolveSplitLayout({
      preferredDirection: "horizontal",
      ratio: 0.5,
      availableWidth: 920,
      availableHeight: 780,
      uiScale: 1,
    })
    expect(wide.mode).toBe("horizontal")
    expect(wide.clampedRatio).toBe(0.5)

    // Narrow desktop width falls back to vertical while preserving preferredDirection
    const narrowWidth = resolveSplitLayout({
      preferredDirection: "horizontal",
      ratio: 0.5,
      availableWidth: 420,
      availableHeight: 720,
      uiScale: 1,
    })
    expect(narrowWidth.mode).toBe("vertical")

    // High uiScale or cramped height falls back to single-pane switcher
    const crampedHeight = resolveSplitLayout({
      preferredDirection: "vertical",
      ratio: 0.5,
      availableWidth: 420,
      availableHeight: 280,
      uiScale: 1,
    })
    expect(crampedHeight.mode).toBe("single-fallback")

    // Ratio clamps cleanly to min/max bounds
    expect(clampSplitRatio(0.05, 0.25, 0.75)).toBe(0.25)
    expect(clampSplitRatio(0.95, 0.25, 0.75)).toBe(0.75)
  })

  test("handles dock and reorder drop intents across single and split modes", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, makeSource("s1", "A.pdf"))
    state = pinOrOpenPinnedTab(state, makeSource("s2", "B.pdf"))
    state = pinOrOpenPinnedTab(state, makeSource("s3", "C.pdf"))
    state = focusTab(state, "source:s1")

    // Wrong course is ignored
    const wrongCourse = applySplitDropIntent(state, {
      notebookId: "nb-other",
      kind: "snap",
      tabId: "source:s2",
      edge: "right",
    })
    expect(wrongCourse.type).toBe("noop")

    // Dragging non-active tab s2 to right edge pairs it with active s1
    const snapInactive = applySplitDropIntent(state, {
      notebookId: "nb-1",
      kind: "snap",
      tabId: "source:s2",
      edge: "right",
    })
    expect(snapInactive.type).toBe("applied")
    if (snapInactive.type === "applied") {
      state = snapInactive.state
      expect(state.split).toEqual({
        paneTabIds: ["source:s1", "source:s2"],
        activePane: 1,
        direction: "horizontal",
        ratio: 0.5,
      })
    }

    // Dragging 3rd tab s3 onto pane 0 replaces pane 0 while preserving direction
    const snapOntoPane = applySplitDropIntent(state, {
      notebookId: "nb-1",
      kind: "snap",
      tabId: "source:s3",
      edge: "top",
      targetPane: 0,
    })
    expect(snapOntoPane.type).toBe("applied")
    if (snapOntoPane.type === "applied") {
      state = snapOntoPane.state
      expect(state.split?.paneTabIds).toEqual(["source:s3", "source:s2"])
      expect(state.split?.direction).toBe("horizontal")
      expect(state.split?.activePane).toBe(0)
    }

    // Dragging displayed s2 onto pane 0 swaps panes
    const snapOtherDisplayed = applySplitDropIntent(state, {
      notebookId: "nb-1",
      kind: "snap",
      tabId: "source:s2",
      edge: "left",
      targetPane: 0,
    })
    expect(snapOtherDisplayed.type).toBe("applied")
    if (snapOtherDisplayed.type === "applied") {
      state = snapOtherDisplayed.state
      expect(state.split?.paneTabIds).toEqual(["source:s2", "source:s3"])
    }

    // In single mode, dragging the active tab requests opening the content picker
    state = exitSplitMode(state)
    const activeId = state.activeTabId!
    const snapActive = applySplitDropIntent(state, {
      notebookId: "nb-1",
      kind: "snap",
      tabId: activeId,
      edge: "bottom",
    })
    expect(snapActive).toEqual({
      type: "open-picker",
      anchorTabId: activeId,
      anchorPane: 1,
      direction: "vertical",
    })

    // Reorder drop reorders without altering split/active
    const dropReorder: WorkspaceTabDrop = {
      notebookId: "nb-1",
      kind: "reorder",
      tabId: "source:s3",
      targetTabId: "source:s1",
      placement: "before",
    }
    const reordered = applySplitDropIntent(state, dropReorder)
    expect(reordered.type).toBe("applied")
    if (reordered.type === "applied") {
      expect(reordered.state.tabs.map((t) => t.id)).toEqual([
        "source:s3",
        "source:s1",
        "source:s2",
      ])
    }
  })

  test("replaces pane tab and swaps cleanly if selected tab is in the opposite pane", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, makeSource("s1", "1.pdf"))
    state = pinOrOpenPinnedTab(state, makeSource("s2", "2.pdf"))
    state = pinOrOpenPinnedTab(state, makeSource("s3", "3.pdf"))
    state = enterSplitMode(state, {
      anchorTabId: "source:s1",
      otherTabId: "source:s2",
      direction: "horizontal",
      activePane: 0,
    })

    state = replaceSplitPaneTab(state, 1, "source:s3")
    expect(state.split?.paneTabIds).toEqual(["source:s1", "source:s3"])
    expect(state.split?.activePane).toBe(1)

    state = setSplitDirection(state, "vertical")
    expect(state.split?.direction).toBe("vertical")
  })

  test("commits enter-split and replace-pane selections while protecting anchored/opposite ephemeral slots", () => {
    let state = createEmptyNotebookTabs("nb-1")
    state = openEphemeralTab(state, makeNotes())

    // Enter split from ephemeral editable notes with a read-only saved note (also feature ephemeral):
    // must keep editable notes in pane 0 and open read-only note in pane 1!
    state = commitEnterSplitWithSelection(state, {
      anchorTabId: "notes",
      anchorPane: 0,
      direction: "horizontal",
      selection: {
        kind: "tab-input",
        input: makeReadOnlyNote("n1", "已保存笔记"),
      },
    })
    expect(state.split?.paneTabIds).toEqual(["notes", "note:n1"])
    expect(state.split?.activePane).toBe(1)
    expect(state.tabs.map((t) => t.id)).toEqual(["notes", "note:n1"])

    // Replace pane 1 with another read-only saved note -> replaces note:n1 while preserving notes in pane 0
    state = commitReplaceSplitPaneWithSelection(state, {
      targetPane: 1,
      selection: {
        kind: "tab-input",
        input: makeReadOnlyNote("n2", "第二篇笔记"),
      },
    })
    expect(state.split?.paneTabIds).toEqual(["notes", "note:n2"])
    expect(state.tabs.map((t) => t.id)).toEqual(["notes", "note:n2"])
  })
})
