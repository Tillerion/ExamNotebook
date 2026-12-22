import { storage as scopedStorage } from "../../cloud/client"
import type { SourceKind } from "../sources/types"
import type { StudioItem, StudioItemKind } from "../studio/studioModel"

export type TabSlot = "source" | "feature" | "conversation"

export type SplitDirection = "horizontal" | "vertical"

export interface NotebookSplitState {
  paneTabIds: [string, string]
  activePane: 0 | 1
  direction: SplitDirection
  ratio: number
}

export type WorkspaceCenterTab = (
  | {
      id: "start"
      kind: "start"
      notebookId: string
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: "reader-empty"
      kind: "reader-empty"
      notebookId: string
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: `source:${string}`
      kind: "source"
      notebookId: string
      sourceId: string
      sourceKind?: SourceKind
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: "notes"
      kind: "notes"
      notebookId: string
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: `note:${string}`
      kind: "note-readonly"
      notebookId: string
      noteId: string
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: "conversations"
      kind: "conversations"
      notebookId: string
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: `conv:${string}`
      kind: "conversation"
      notebookId: string
      conversationId: string
      title: string
      closable: true
      pinned: boolean
    }
  | {
      id: `studio:${string}`
      kind: "studio"
      notebookId: string
      studioItemId: string
      studioKind: StudioItemKind
      studioTargetId?: string
      createRequest?: number
      title: string
      closable: true
      pinned: boolean
    }) & { preview?: boolean; returnToTabId?: string }

export type WorkspaceCenterTabInput =
  | Omit<Extract<WorkspaceCenterTab, { kind: "start" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "reader-empty" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "source" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "notes" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "note-readonly" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "conversations" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "conversation" }>, "pinned">
  | Omit<Extract<WorkspaceCenterTab, { kind: "studio" }>, "pinned">

export interface NotebookTabsState {
  notebookId: string
  tabs: WorkspaceCenterTab[]
  activeTabId: string | null
  recentTabIds: string[]
  split: NotebookSplitState | null
}

export type PersistedPinnedTabRef =
  | { kind: "source"; sourceId: string }
  | { kind: "notes" }
  | { kind: "note-readonly"; noteId: string }
  | { kind: "conversations" }
  | { kind: "conversation"; conversationId: string }
  | { kind: "studio"; studioItemId: string; studioTargetId?: string }

export const PINNED_TABS_STORAGE_KEY = "examnotebook.workspace.pinnedTabs.v1"
const MAX_STORED_NOTEBOOKS = 50
const MAX_STORED_TABS_PER_NOTEBOOK = 30

export function createEmptyNotebookTabs(notebookId: string): NotebookTabsState {
  return {
    notebookId,
    tabs: [],
    activeTabId: null,
    recentTabIds: [],
    split: null,
  }
}

export function sourceTabId(sourceId: string): `source:${string}` {
  return `source:${sourceId}`
}

export function readOnlyNoteTabId(noteId: string): `note:${string}` {
  return `note:${noteId}`
}

export function conversationTabId(conversationId: string): `conv:${string}` {
  return `conv:${conversationId}`
}

export function studioTabId(studioItemId: string, targetId?: string): `studio:${string}` {
  return targetId ? `studio:${studioItemId}:${encodeURIComponent(targetId)}` : `studio:${studioItemId}`
}

export function getTabSlot(kind: WorkspaceCenterTab["kind"]): TabSlot {
  if (kind === "source" || kind === "reader-empty") {
    return "source"
  }
  if (kind === "conversation") {
    return "conversation"
  }
  return "feature"
}

export function touchRecentTabIds(
  recentTabIds: readonly string[],
  tabs: readonly WorkspaceCenterTab[],
  ...promotedIds: (string | null | undefined)[]
): string[] {
  const validIds = new Set<string>(tabs.map((tab) => tab.id))
  const filtered = recentTabIds.filter(
    (id) => validIds.has(id) && !promotedIds.includes(id),
  )
  for (const id of promotedIds) {
    if (id && validIds.has(id) && !filtered.includes(id)) {
      filtered.push(id)
    }
  }
  return filtered
}

function syncExistingTabMeta(
  existing: WorkspaceCenterTab,
  incoming: WorkspaceCenterTabInput,
): WorkspaceCenterTab {
  if (existing.kind === "source" && incoming.kind === "source") {
    const nextKind = incoming.sourceKind ?? existing.sourceKind
    if (existing.title === incoming.title && existing.sourceKind === nextKind) {
      return existing
    }
    return { ...existing, title: incoming.title, sourceKind: nextKind }
  }
  if (existing.kind === "studio" && incoming.kind === "studio" && incoming.createRequest !== undefined) {
    return { ...existing, title: incoming.title, createRequest: incoming.createRequest }
  }
  if (existing.title === incoming.title) {
    return existing
  }
  return { ...existing, title: incoming.title }
}

function applyFocusToSplitOrSingle(
  state: NotebookTabsState,
  nextTabs: WorkspaceCenterTab[],
  targetId: string,
): NotebookTabsState {
  const split = state.split
  if (!split) {
    return {
      ...state,
      tabs: nextTabs,
      activeTabId: targetId,
      recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, targetId),
    }
  }
  if (split.paneTabIds[0] === targetId) {
    return {
      ...state,
      tabs: nextTabs,
      activeTabId: targetId,
      recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, targetId),
      split: split.activePane === 0 ? split : { ...split, activePane: 0 },
    }
  }
  if (split.paneTabIds[1] === targetId) {
    return {
      ...state,
      tabs: nextTabs,
      activeTabId: targetId,
      recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, targetId),
      split: split.activePane === 1 ? split : { ...split, activePane: 1 },
    }
  }
  const nextPaneIds: [string, string] =
    split.activePane === 0
      ? [targetId, split.paneTabIds[1]]
      : [split.paneTabIds[0], targetId]
  return {
    ...state,
    tabs: nextTabs,
    activeTabId: targetId,
    recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, targetId),
    split: { ...split, paneTabIds: nextPaneIds },
  }
}

function pickMostRecentTabId(
  candidates: readonly WorkspaceCenterTab[],
  recentTabIds: readonly string[],
  preferredId?: string | null,
): string | null {
  if (candidates.length === 0) return null
  if (preferredId && candidates.some((item) => item.id === preferredId)) {
    return preferredId
  }
  const candidateIds = new Set<string>(candidates.map((item) => item.id))
  for (let i = recentTabIds.length - 1; i >= 0; i -= 1) {
    if (candidateIds.has(recentTabIds[i])) {
      return recentTabIds[i]
    }
  }
  return candidates[candidates.length - 1].id
}

/**
 * Single-click / ephemeral rule (supports both single view and dual-pane split):
 * 1) If already open:
 *    - In single view: focus it.
 *    - In split view: if displayed in the other pane, focus that pane; otherwise show in focused pane.
 * 2) If not open:
 *    - In single view: replace ephemeral slot(s) of matching category so only the new ephemeral tab remains.
 *    - In split view:
 *      (a) Prefer replacing focused pane's ephemeral slot if it matches category.
 *      (b) Else reuse most-recent ephemeral tab of matching category NOT displayed in the other pane.
 *      (c) Else (only matching ephemeral tab is in the other pane) open an extra ephemeral tab in focused pane.
 */
export function openEphemeralTab(
  state: NotebookTabsState,
  tabInput: WorkspaceCenterTabInput,
): NotebookTabsState {
  if (tabInput.notebookId !== state.notebookId) {
    return state
  }

  const existingIndex = state.tabs.findIndex((item) => item.id === tabInput.id)
  if (existingIndex !== -1) {
    const existing = state.tabs[existingIndex]
    const updated = syncExistingTabMeta(existing, tabInput)
    const nextTabs =
      updated === existing
        ? state.tabs
        : state.tabs.map((item, i) => (i === existingIndex ? updated : item))

    if (
      updated === existing &&
      state.activeTabId === existing.id &&
      (!state.split || state.split.paneTabIds[state.split.activePane] === existing.id)
    ) {
      return state
    }
    return applyFocusToSplitOrSingle(state, nextTabs, existing.id)
  }

  const targetSlot = getTabSlot(tabInput.kind)
  const newTab: WorkspaceCenterTab = { ...tabInput, pinned: false, preview: true } as WorkspaceCenterTab

  if (!state.split) {
    const ephemeralMatches = state.tabs.filter(
      (item) => !item.pinned && item.preview && getTabSlot(item.kind) === targetSlot,
    )
    if (ephemeralMatches.length > 0) {
      const replaceId = pickMostRecentTabId(
        ephemeralMatches,
        state.recentTabIds,
        state.activeTabId,
      )
      const removeExtraIds = new Set(
        ephemeralMatches
          .filter((item) => item.id !== replaceId)
          .map((item) => item.id),
      )
      const nextTabs: WorkspaceCenterTab[] = []
      for (const item of state.tabs) {
        if (item.id === replaceId) {
          nextTabs.push(newTab)
        } else if (!removeExtraIds.has(item.id)) {
          nextTabs.push(item)
        }
      }
      return {
        ...state,
        tabs: nextTabs,
        activeTabId: newTab.id,
        recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, newTab.id),
      }
    }

    const nextTabs = [...state.tabs, newTab]
    return {
      ...state,
      tabs: nextTabs,
      activeTabId: newTab.id,
      recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, newTab.id),
    }
  }

  // Split mode active
  const split = state.split
  const focusedTabId = split.paneTabIds[split.activePane]
  const otherTabId = split.paneTabIds[split.activePane === 0 ? 1 : 0]
  const focusedTab = state.tabs.find((item) => item.id === focusedTabId)

  // Priority 1: Focused pane holds an ephemeral tab of the same category
  if (
    focusedTab &&
    !focusedTab.pinned &&
    focusedTab.preview &&
    getTabSlot(focusedTab.kind) === targetSlot
  ) {
    const nextTabs = state.tabs.map((item) =>
      item.id === focusedTab.id ? newTab : item,
    )
    return applyFocusToSplitOrSingle(state, nextTabs, newTab.id)
  }

  // Priority 2: Reuse most recently opened ephemeral tab of same category not displayed in other pane
  const reusableEphemerals = state.tabs.filter(
    (item) =>
      !item.pinned &&
      item.preview && getTabSlot(item.kind) === targetSlot &&
      item.id !== otherTabId,
  )
  if (reusableEphemerals.length > 0) {
    const replaceId = pickMostRecentTabId(
      reusableEphemerals,
      state.recentTabIds,
    )
    const removeExtraIds = new Set(
      reusableEphemerals
        .filter((item) => item.id !== replaceId)
        .map((item) => item.id),
    )
    const nextTabs: WorkspaceCenterTab[] = []
    for (const item of state.tabs) {
      if (item.id === replaceId) {
        nextTabs.push(newTab)
      } else if (!removeExtraIds.has(item.id)) {
        nextTabs.push(item)
      }
    }
    return applyFocusToSplitOrSingle(state, nextTabs, newTab.id)
  }

  // Priority 3: Only matching ephemeral tab is in the other pane (or none exists) -> append extra
  const nextTabs = [...state.tabs, newTab]
  return applyFocusToSplitOrSingle(state, nextTabs, newTab.id)
}

export function openRegularTab(
  state: NotebookTabsState,
  tabInput: WorkspaceCenterTabInput,
): NotebookTabsState {
  if (tabInput.notebookId !== state.notebookId) return state
  const existing = state.tabs.find((item) => item.id === tabInput.id)
  if (existing) {
    const tab = syncExistingTabMeta(existing, tabInput)
    const updated = tab.preview ? { ...tab, preview: false } : tab
    const tabs = updated === existing ? state.tabs : state.tabs.map((item) => item.id === existing.id ? updated : item)
    return applyFocusToSplitOrSingle(state, tabs, updated.id)
  }
  const tab: WorkspaceCenterTab = { ...tabInput, pinned: false, returnToTabId: state.activeTabId ?? undefined }
  const anchorIndex = state.tabs.findIndex((item) => item.id === state.activeTabId)
  const tabs = state.tabs.slice()
  tabs.splice(anchorIndex === -1 ? tabs.length : anchorIndex + 1, 0, tab)
  return applyFocusToSplitOrSingle(state, tabs, tab.id)
}

/**
 * Focuses and pins an open tab, or creates a pinned tab without replacing a preview.
 */
export function pinOrOpenPinnedTab(
  state: NotebookTabsState,
  tabInput: WorkspaceCenterTabInput,
): NotebookTabsState {
  if (tabInput.notebookId !== state.notebookId) {
    return state
  }
  const existingIndex = state.tabs.findIndex((item) => item.id === tabInput.id)
  if (existingIndex !== -1) {
    const existing = state.tabs[existingIndex]
    const synced = syncExistingTabMeta(existing, tabInput)
    const promoted = synced.pinned
      ? synced
      : ({ ...synced, pinned: true } as WorkspaceCenterTab)
    const nextTabs =
      promoted === existing
        ? state.tabs
        : state.tabs.map((item, idx) => (idx === existingIndex ? promoted : item))
    if (
      promoted === existing &&
      state.activeTabId === existing.id &&
      (!state.split || state.split.paneTabIds[state.split.activePane] === existing.id)
    ) {
      return state
    }
    return applyFocusToSplitOrSingle(state, nextTabs, existing.id)
  }

  const newTab: WorkspaceCenterTab = { ...tabInput, pinned: true } as WorkspaceCenterTab
  const nextTabs = [...state.tabs, newTab]
  return applyFocusToSplitOrSingle(state, nextTabs, newTab.id)
}

/**
 * Opens a real source tab while removing "reader-empty" safely without accidentally
 * tearing down an active split view if "reader-empty" is shown in the opposite pane.
 */
export function openSourceTabSafely(
  state: NotebookTabsState,
  tabInput: Extract<WorkspaceCenterTabInput, { kind: "source" }>,
  options?: { pin?: boolean },
): NotebookTabsState {
  if (tabInput.notebookId !== state.notebookId) return state
  const pin = Boolean(options?.pin)
  const split = state.split
  if (!split) {
    const withoutEmpty = closeTab(state, "reader-empty")
    return pin
      ? pinOrOpenPinnedTab(withoutEmpty, tabInput)
      : openEphemeralTab(withoutEmpty, tabInput)
  }
  const otherPaneTabId = split.paneTabIds[split.activePane === 0 ? 1 : 0]
  const focusedPaneTabId = split.paneTabIds[split.activePane]
  let base = state
  if (
    state.tabs.some((t) => t.id === "reader-empty") &&
    otherPaneTabId !== "reader-empty" &&
    focusedPaneTabId !== "reader-empty"
  ) {
    base = closeTab(state, "reader-empty")
  }
  if (pin && focusedPaneTabId === "reader-empty") {
    const existingIndex = base.tabs.findIndex((t) => t.id === tabInput.id)
    if (existingIndex === -1) {
      const newPinned: WorkspaceCenterTab = {
        ...tabInput,
        pinned: true,
      } as WorkspaceCenterTab
      const nextTabs = base.tabs.map((t) =>
        t.id === "reader-empty" ? newPinned : t,
      )
      return applyFocusToSplitOrSingle(base, nextTabs, newPinned.id)
    }
  }
  return pin ? pinOrOpenPinnedTab(base, tabInput) : openEphemeralTab(base, tabInput)
}

export function promoteEphemeralTab(
  state: NotebookTabsState,
  tabId: string,
): NotebookTabsState {
  const index = state.tabs.findIndex(
    (item) => item.id === tabId && item.notebookId === state.notebookId,
  )
  if (index === -1) return state
  const target = state.tabs[index]
  if (!target.preview) return state
  const nextTabs = state.tabs.map((item, idx) =>
    idx === index ? ({ ...item, preview: false } as WorkspaceCenterTab) : item,
  )
  return {
    ...state,
    tabs: nextTabs,
  }
}

export function pinTabById(
  state: NotebookTabsState,
  tabId: string,
): NotebookTabsState {
  const index = state.tabs.findIndex(
    (item) => item.id === tabId && item.notebookId === state.notebookId,
  )
  if (index === -1) return state
  const target = state.tabs[index]
  if (target.kind === "start") return state
  const nextTabs = target.pinned
    ? state.tabs
    : state.tabs.map((item, idx) =>
        idx === index ? ({ ...item, pinned: true } as WorkspaceCenterTab) : item,
      )

  if (!state.split) {
    if (target.pinned && state.activeTabId === target.id) return state
    return {
      ...state,
      tabs: nextTabs,
      activeTabId: target.id,
      recentTabIds: touchRecentTabIds(state.recentTabIds, nextTabs, target.id),
    }
  }

  // In split mode: if tab is already displayed in a pane, focus that pane; if in background, just pin in place.
  if (state.split.paneTabIds[0] === target.id) {
    return applyFocusToSplitOrSingle(state, nextTabs, target.id)
  }
  if (state.split.paneTabIds[1] === target.id) {
    return applyFocusToSplitOrSingle(state, nextTabs, target.id)
  }
  if (nextTabs === state.tabs) return state
  return {
    ...state,
    tabs: nextTabs,
  }
}

// Backwards-compatible alias for unit callers; uses ephemeral single-slot opening.
export function openOrFocusTab(
  state: NotebookTabsState,
  tab: WorkspaceCenterTabInput | WorkspaceCenterTab,
): NotebookTabsState {
  if ("pinned" in tab && tab.pinned) {
    return pinOrOpenPinnedTab(state, tab)
  }
  return openEphemeralTab(state, tab)
}

export function focusTab(
  state: NotebookTabsState,
  tabId: string,
): NotebookTabsState {
  const exists = state.tabs.some(
    (item) => item.id === tabId && item.notebookId === state.notebookId,
  )
  if (!exists) {
    return state
  }
  if (!state.split && state.activeTabId === tabId) {
    return state
  }
  if (
    state.split &&
    state.split.paneTabIds[state.split.activePane] === tabId &&
    state.activeTabId === tabId
  ) {
    return state
  }
  return applyFocusToSplitOrSingle(state, state.tabs, tabId)
}

export function closeTab(
  state: NotebookTabsState,
  tabId: string,
): NotebookTabsState {
  const index = state.tabs.findIndex(
    (item) => item.id === tabId && item.notebookId === state.notebookId,
  )
  if (index === -1) {
    return state
  }
  const nextTabs = state.tabs.filter((item) => item.id !== tabId)
  const nextRecent = state.recentTabIds.filter((id) => id !== tabId)

  if (nextTabs.length === 0) {
    return {
      ...state,
      tabs: [],
      activeTabId: null,
      recentTabIds: [],
      split: null,
    }
  }

  // If closing a split pane, return the surviving pane cleanly to single mode.
  if (state.split) {
    const [pane0, pane1] = state.split.paneTabIds
    if (pane0 === tabId || pane1 === tabId) {
      const survivorId = pane0 === tabId ? pane1 : pane0
      const survivorExists = nextTabs.some((item) => item.id === survivorId)
      const nextActiveId = survivorExists
        ? survivorId
        : (nextTabs[Math.min(index, nextTabs.length - 1)]?.id ?? null)
      return {
        ...state,
        tabs: nextTabs,
        activeTabId: nextActiveId,
        recentTabIds: touchRecentTabIds(nextRecent, nextTabs, nextActiveId),
        split: null,
      }
    }
    // Closing a non-displayed background tab keeps split view intact.
    return {
      ...state,
      tabs: nextTabs,
      recentTabIds: nextRecent,
    }
  }

  if (state.activeTabId !== tabId) {
    return {
      ...state,
      tabs: nextTabs,
      recentTabIds: nextRecent,
    }
  }
  // Prefer adjacent right tab; if closed rightmost, select adjacent left tab.
  const nextActive = nextTabs.find((tab) => tab.id === state.tabs[index].returnToTabId)
    ?? nextTabs[Math.min(index, nextTabs.length - 1)]
  return {
    ...state,
    tabs: nextTabs,
    activeTabId: nextActive ? nextActive.id : null,
    recentTabIds: nextRecent,
  }
}

export function reorderTab(
  state: NotebookTabsState,
  params: {
    tabId: string
    targetTabId: string
    placement: "before" | "after"
  },
): NotebookTabsState {
  const { tabId, targetTabId, placement } = params
  if (tabId === targetTabId) return state
  const fromIndex = state.tabs.findIndex(
    (item) => item.id === tabId && item.notebookId === state.notebookId,
  )
  const toTargetExists = state.tabs.some(
    (item) => item.id === targetTabId && item.notebookId === state.notebookId,
  )
  if (fromIndex === -1 || !toTargetExists) return state

  const moving = state.tabs[fromIndex]
  const withoutMoving = state.tabs.filter((item) => item.id !== tabId)
  const targetIndex = withoutMoving.findIndex((item) => item.id === targetTabId)
  if (targetIndex === -1) return state

  const insertIndex = placement === "before" ? targetIndex : targetIndex + 1
  const nextTabs = [
    ...withoutMoving.slice(0, insertIndex),
    moving,
    ...withoutMoving.slice(insertIndex),
  ]

  if (nextTabs.every((item, idx) => item.id === state.tabs[idx]?.id)) {
    return state
  }
  return {
    ...state,
    tabs: nextTabs,
  }
}

export function moveTabByDirection(
  state: NotebookTabsState,
  tabId: string,
  direction: "left" | "right",
): NotebookTabsState {
  const index = state.tabs.findIndex(
    (item) => item.id === tabId && item.notebookId === state.notebookId,
  )
  if (index === -1) return state
  const targetIndex = direction === "left" ? index - 1 : index + 1
  if (targetIndex < 0 || targetIndex >= state.tabs.length) {
    return state
  }
  const nextTabs = [...state.tabs]
  const [moved] = nextTabs.splice(index, 1)
  nextTabs.splice(targetIndex, 0, moved)
  return {
    ...state,
    tabs: nextTabs,
  }
}

export function updateTabMeta(
  state: NotebookTabsState,
  tabId: string,
  patch: { title?: string; sourceKind?: SourceKind },
): NotebookTabsState {
  let changed = false
  const nextTabs = state.tabs.map((item) => {
    if (item.id !== tabId) return item
    const nextTitle = patch.title !== undefined ? patch.title : item.title
    if (item.kind === "source") {
      const nextKind =
        patch.sourceKind !== undefined ? patch.sourceKind : item.sourceKind
      if (nextTitle === item.title && nextKind === item.sourceKind) return item
      changed = true
      return { ...item, title: nextTitle, sourceKind: nextKind }
    }
    if (nextTitle === item.title) return item
    changed = true
    return { ...item, title: nextTitle }
  })
  return changed ? { ...state, tabs: nextTabs } : state
}

function isSafeNonEmptyId(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 160 &&
    value.trim() === value
  )
}

function sanitizePinnedRef(raw: unknown): PersistedPinnedTabRef | null {
  if (!raw || typeof raw !== "object") return null
  const record = raw as Record<string, unknown>
  switch (record.kind) {
    case "source":
      return isSafeNonEmptyId(record.sourceId)
        ? { kind: "source", sourceId: record.sourceId }
        : null
    case "notes":
      return { kind: "notes" }
    case "note-readonly":
      return isSafeNonEmptyId(record.noteId)
        ? { kind: "note-readonly", noteId: record.noteId }
        : null
    case "conversations":
      // Legacy standalone "全部会话" center hub is deprecated in V2-4 in favor of Left Drawer.
      return null
    case "conversation":
      return isSafeNonEmptyId(record.conversationId)
        ? { kind: "conversation", conversationId: record.conversationId }
        : null
    case "studio":
      return isSafeNonEmptyId(record.studioItemId)
        ? { kind: "studio", studioItemId: record.studioItemId,
          ...(isSafeNonEmptyId(record.studioTargetId) ? { studioTargetId: record.studioTargetId } : {}) }
        : null
    default:
      return null
  }
}

function refKey(ref: PersistedPinnedTabRef): string {
  switch (ref.kind) {
    case "source":
      return sourceTabId(ref.sourceId)
    case "notes":
      return "notes"
    case "note-readonly":
      return readOnlyNoteTabId(ref.noteId)
    case "conversations":
      return "conversations"
    case "conversation":
      return conversationTabId(ref.conversationId)
    case "studio":
      return studioTabId(ref.studioItemId, ref.studioTargetId)
  }
}

export function sanitizePersistedPinnedTabs(
  raw: unknown,
): Record<string, PersistedPinnedTabRef[]> {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return {}
  }
  const result: Record<string, PersistedPinnedTabRef[]> = {}
  const entries = Object.entries(raw as Record<string, unknown>)
  for (const [notebookId, list] of entries) {
    if (Object.keys(result).length >= MAX_STORED_NOTEBOOKS) break
    if (!isSafeNonEmptyId(notebookId) || !Array.isArray(list)) continue
    const seen = new Set<string>()
    const cleaned: PersistedPinnedTabRef[] = []
    for (const item of list) {
      if (cleaned.length >= MAX_STORED_TABS_PER_NOTEBOOK) break
      const valid = sanitizePinnedRef(item)
      if (!valid) continue
      const key = refKey(valid)
      if (seen.has(key)) continue
      seen.add(key)
      cleaned.push(valid)
    }
    if (cleaned.length > 0) {
      result[notebookId] = cleaned
    }
  }
  return result
}

export function loadPersistedPinnedTabs(
  storage?: Pick<Storage, "getItem"> | null,
): Record<string, PersistedPinnedTabRef[]> {
  try {
    const store =
      storage !== undefined
        ? storage
        : typeof window !== "undefined"
          ? scopedStorage("localStorage")
          : null
    if (!store) return {}
    const raw = store.getItem(PINNED_TABS_STORAGE_KEY)
    if (!raw) return {}
    return sanitizePersistedPinnedTabs(JSON.parse(raw))
  } catch {
    return {}
  }
}

export function savePersistedPinnedTabs(
  byNotebook: Record<string, PersistedPinnedTabRef[]>,
  storage?: Pick<Storage, "setItem"> | null,
): void {
  try {
    const store =
      storage !== undefined
        ? storage
        : typeof window !== "undefined"
          ? scopedStorage("localStorage")
          : null
    if (!store) return
    store.setItem(
      PINNED_TABS_STORAGE_KEY,
      JSON.stringify(sanitizePersistedPinnedTabs(byNotebook)),
    )
  } catch {
    // Ignore storage quota or security restrictions cleanly.
  }
}

export function extractPinnedTabRefs(
  tabs: readonly WorkspaceCenterTab[],
): PersistedPinnedTabRef[] {
  const refs: PersistedPinnedTabRef[] = []
  for (const tab of tabs) {
    if (!tab.pinned) continue
    switch (tab.kind) {
      case "source":
        refs.push({ kind: "source", sourceId: tab.sourceId })
        break
      case "notes":
        refs.push({ kind: "notes" })
        break
      case "note-readonly":
        refs.push({ kind: "note-readonly", noteId: tab.noteId })
        break
      case "conversations":
        refs.push({ kind: "conversations" })
        break
      case "conversation":
        refs.push({ kind: "conversation", conversationId: tab.conversationId })
        break
      case "studio":
        refs.push({ kind: "studio", studioItemId: tab.studioItemId,
          ...(tab.studioTargetId ? { studioTargetId: tab.studioTargetId } : {}) })
        break
      case "reader-empty":
      case "start":
        break
    }
  }
  return refs
}

export function hydratePinnedTabsForNotebook(params: {
  notebookId: string
  notebookArchived: boolean
  refs: readonly PersistedPinnedTabRef[]
  studioItems: readonly StudioItem[]
}): NotebookTabsState {
  const { notebookId, notebookArchived, refs, studioItems } = params
  if (!notebookId || notebookArchived || refs.length === 0) {
    return createEmptyNotebookTabs(notebookId)
  }

  const studioMap = new Map<string, StudioItem>()
  for (const item of studioItems) {
    if (item.notebookId === notebookId) {
      studioMap.set(item.id, item)
    }
  }

  const seen = new Set<string>()
  const tabs: WorkspaceCenterTab[] = []
  for (const ref of refs) {
    let tab: WorkspaceCenterTab | null = null
    switch (ref.kind) {
      case "source":
        tab = {
          id: sourceTabId(ref.sourceId),
          kind: "source",
          notebookId,
          sourceId: ref.sourceId,
          title: "资料阅读",
          closable: true,
          pinned: true,
        }
        break
      case "notes":
        tab = {
          id: "notes",
          kind: "notes",
          notebookId,
          title: "笔记",
          closable: true,
          pinned: true,
        }
        break
      case "note-readonly":
        tab = {
          id: readOnlyNoteTabId(ref.noteId),
          kind: "note-readonly",
          notebookId,
          noteId: ref.noteId,
          title: "保存笔记",
          closable: true,
          pinned: true,
        }
        break
      case "conversations":
        // Legacy standalone "全部会话" center hub deprecated in V2-4.
        break
      case "conversation":
        tab = {
          id: conversationTabId(ref.conversationId),
          kind: "conversation",
          notebookId,
          conversationId: ref.conversationId,
          title: "会话记录",
          closable: true,
          pinned: true,
        }
        break
      case "studio": {
        const matched = studioMap.get(ref.studioItemId)
        if (!matched) break
        tab = {
          id: studioTabId(matched.id, ref.studioTargetId),
          kind: "studio",
          notebookId,
          studioItemId: matched.id,
          ...(ref.studioTargetId ? { studioTargetId: ref.studioTargetId } : {}),
          studioKind: matched.iconKind,
          title: matched.title,
          closable: true,
          pinned: true,
        }
        break
      }
    }
    if (!tab || seen.has(tab.id)) continue
    seen.add(tab.id)
    tabs.push(tab)
  }

  const activeTabId = tabs[0]?.id ?? null
  return {
    notebookId,
    tabs,
    activeTabId,
    recentTabIds: activeTabId ? [activeTabId] : [],
    split: null,
  }
}
