import { describe, expect, test } from "vitest"
import {
  conversationTabId,
  createEmptyNotebookTabs,
  getTabSlot,
  hydratePinnedTabsForNotebook,
  openEphemeralTab,
  openRegularTab,
  promoteEphemeralTab,
  sanitizePersistedPinnedTabs,
  sourceTabId,
} from "./tabModel"

describe("V2-4 conversation preview slot & tab explosion prevention", () => {
  const nb = "nb-1"

  test("gives conversation its own ephemeral slot without replacing source or notes preview tabs", () => {
    expect(getTabSlot("conversation")).toBe("conversation")
    expect(getTabSlot("notes")).toBe("feature")
    expect(getTabSlot("source")).toBe("source")

    let state = createEmptyNotebookTabs(nb)
    state = openEphemeralTab(state, {
      id: sourceTabId("src-1"),
      kind: "source",
      notebookId: nb,
      sourceId: "src-1",
      title: "教材.pdf",
      closable: true,
    })
    state = openEphemeralTab(state, {
      id: "notes",
      kind: "notes",
      notebookId: nb,
      title: "笔记",
      closable: true,
    })
    state = openEphemeralTab(state, {
      id: conversationTabId("c1"),
      kind: "conversation",
      notebookId: nb,
      conversationId: "c1",
      title: "历史对话一",
      closable: true,
    })

    // All 3 preview slots (source, feature, conversation) coexist cleanly
    expect(state.tabs.map((t) => t.id)).toEqual(["source:src-1", "notes", "conv:c1"])
    expect(state.tabs.every((t) => t.preview)).toBe(true)

    // Clicking another history conversation replaces ONLY the ephemeral conversation slot
    state = openEphemeralTab(state, {
      id: conversationTabId("c2"),
      kind: "conversation",
      notebookId: nb,
      conversationId: "c2",
      title: "历史对话二",
      closable: true,
    })
    expect(state.tabs.map((t) => t.id)).toEqual(["source:src-1", "notes", "conv:c2"])

    // Sending a message promotes c2 to a normal regular tab; clicking c3 opens a fresh preview beside c2
    state = promoteEphemeralTab(state, conversationTabId("c2"))
    expect(state.tabs.find((t) => t.id === "conv:c2")?.preview).toBe(false)

    state = openEphemeralTab(state, {
      id: conversationTabId("c3"),
      kind: "conversation",
      notebookId: nb,
      conversationId: "c3",
      title: "历史对话三",
      closable: true,
    })
    expect(state.tabs.map((t) => t.id)).toEqual(["source:src-1", "notes", "conv:c2", "conv:c3"])

    // Opening c3 again via regular open removes preview flag cleanly without duplicating
    state = openRegularTab(state, {
      id: conversationTabId("c3"),
      kind: "conversation",
      notebookId: nb,
      conversationId: "c3",
      title: "历史对话三",
      closable: true,
    })
    expect(state.tabs.find((t) => t.id === "conv:c3")?.preview).toBe(false)
    expect(state.tabs.filter((t) => t.kind === "conversation")).toHaveLength(2)
  })

  test("drops deprecated standalone conversations hub refs on sanitize & hydrate", () => {
    const cleaned = sanitizePersistedPinnedTabs({
      [nb]: [
        { kind: "conversations" },
        { kind: "conversation", conversationId: "c1" },
      ],
    })
    expect(cleaned[nb]).toEqual([{ kind: "conversation", conversationId: "c1" }])

    const hydrated = hydratePinnedTabsForNotebook({
      notebookId: nb,
      notebookArchived: false,
      refs: [{ kind: "conversations" }, { kind: "notes" }],
      studioItems: [],
    })
    expect(hydrated.tabs.map((t) => t.id)).toEqual(["notes"])
  })
})
