import { normalizeUiScale } from "../preferences"
import type { WorkspaceSnapEdge, WorkspaceTabDrop } from "./tabInteractionContracts"
import {
  getTabSlot,
  type NotebookTabsState,
  openEphemeralTab,
  openRegularTab,
  reorderTab,
  type SplitDirection,
  touchRecentTabIds,
  type WorkspaceCenterTab,
  type WorkspaceCenterTabInput,
} from "./tabModel"

export const DEFAULT_SPLIT_RATIO = 0.5
export const MIN_SPLIT_RATIO = 0.15
export const MAX_SPLIT_RATIO = 0.85
export const MIN_SPLIT_PANE_WIDTH_PX = 240
export const MIN_SPLIT_PANE_HEIGHT_PX = 140
export const MIN_VERTICAL_STACK_WIDTH_PX = 220
export const SPLIT_PANE_HEADER_PX = 34
export const SPLIT_DIVIDER_PX = 1
export const SPLIT_RESIZE_STEP = 0.04
export const SPLIT_RESIZE_LARGE_STEP = 0.1
export const NARROW_PANE_STACK_WIDTH_PX = 520

export type SplitLayoutMode = "horizontal" | "vertical" | "single-fallback"

export interface SplitLayoutResolution {
  mode: SplitLayoutMode
  minRatio: number
  maxRatio: number
  clampedRatio: number
  pane0Narrow: boolean
  pane1Narrow: boolean
}

export function clampSplitRatio(
  ratio: number,
  minRatio = MIN_SPLIT_RATIO,
  maxRatio = MAX_SPLIT_RATIO,
): number {
  const safeMin = Math.max(MIN_SPLIT_RATIO, Math.min(0.49, minRatio))
  const safeMax = Math.min(MAX_SPLIT_RATIO, Math.max(0.51, maxRatio))
  if (!Number.isFinite(ratio)) return DEFAULT_SPLIT_RATIO
  const clamped = Math.min(safeMax, Math.max(safeMin, ratio))
  return Math.round(clamped * 1000) / 1000
}

export function resolveSplitLayout(params: {
  preferredDirection: SplitDirection
  ratio: number
  availableWidth: number
  availableHeight: number
  uiScale?: number
}): SplitLayoutResolution {
  const uiScale = normalizeUiScale(params.uiScale ?? 1)
  const width =
    Number.isFinite(params.availableWidth) && params.availableWidth > 0
      ? params.availableWidth
      : 920
  const height =
    Number.isFinite(params.availableHeight) && params.availableHeight > 0
      ? params.availableHeight
      : 780

  const minPaneWidth = Math.round(MIN_SPLIT_PANE_WIDTH_PX * uiScale)
  const minStackWidth = Math.round(MIN_VERTICAL_STACK_WIDTH_PX * uiScale)
  const minPaneHeight = Math.round(MIN_SPLIT_PANE_HEIGHT_PX * uiScale)
  const headerHeight = Math.round(SPLIT_PANE_HEADER_PX * uiScale)
  const narrowThreshold = Math.round(NARROW_PANE_STACK_WIDTH_PX * uiScale)

  const canHorizontal = width >= minPaneWidth * 2 + SPLIT_DIVIDER_PX + 8
  const canVertical =
    width >= minStackWidth &&
    height >= minPaneHeight * 2 + headerHeight * 2 + SPLIT_DIVIDER_PX + 8

  let mode: SplitLayoutMode
  if (params.preferredDirection === "horizontal") {
    mode = canHorizontal
      ? "horizontal"
      : canVertical
        ? "vertical"
        : "single-fallback"
  } else {
    mode = canVertical ? "vertical" : "single-fallback"
  }

  let minRatio = MIN_SPLIT_RATIO
  let maxRatio = MAX_SPLIT_RATIO
  if (mode === "horizontal") {
    const axisSpan = Math.max(1, width - SPLIT_DIVIDER_PX)
    minRatio = Math.max(MIN_SPLIT_RATIO, Math.min(0.48, minPaneWidth / axisSpan))
    maxRatio = 1 - minRatio
  } else if (mode === "vertical") {
    const axisSpan = Math.max(1, height - headerHeight * 2 - SPLIT_DIVIDER_PX)
    minRatio = Math.max(MIN_SPLIT_RATIO, Math.min(0.48, minPaneHeight / axisSpan))
    maxRatio = 1 - minRatio
  }

  const clampedRatio = clampSplitRatio(params.ratio, minRatio, maxRatio)
  const pane0Width =
    mode === "horizontal"
      ? Math.max(0, (width - SPLIT_DIVIDER_PX) * clampedRatio)
      : width
  const pane1Width =
    mode === "horizontal"
      ? Math.max(0, (width - SPLIT_DIVIDER_PX) * (1 - clampedRatio))
      : width

  return {
    mode,
    minRatio,
    maxRatio,
    clampedRatio,
    pane0Narrow: pane0Width < narrowThreshold,
    pane1Narrow: pane1Width < narrowThreshold,
  }
}

export function enterSplitMode(
  state: NotebookTabsState,
  params: {
    anchorTabId: string
    otherTabId: string
    direction: SplitDirection
    anchorPane?: 0 | 1
    activePane?: 0 | 1
  },
): NotebookTabsState {
  const { anchorTabId, otherTabId, direction, anchorPane = 0, activePane } = params
  if (anchorTabId === otherTabId) return state
  const hasAnchor = state.tabs.some((tab) => tab.id === anchorTabId)
  const hasOther = state.tabs.some((tab) => tab.id === otherTabId)
  if (!hasAnchor || !hasOther) return state

  const paneTabIds: [string, string] =
    anchorPane === 0 ? [anchorTabId, otherTabId] : [otherTabId, anchorTabId]
  const nextActivePane: 0 | 1 = activePane ?? (anchorPane === 0 ? 1 : 0)
  const nextActiveTabId = paneTabIds[nextActivePane]

  return {
    ...state,
    activeTabId: nextActiveTabId,
    recentTabIds: touchRecentTabIds(
      state.recentTabIds,
      state.tabs,
      anchorTabId,
      otherTabId,
      nextActiveTabId,
    ),
    split: {
      paneTabIds,
      activePane: nextActivePane,
      direction,
      ratio: DEFAULT_SPLIT_RATIO,
    },
  }
}

export function swapSplitPanes(state: NotebookTabsState): NotebookTabsState {
  if (!state.split) return state
  const [leftId, rightId] = state.split.paneTabIds
  const nextActivePane: 0 | 1 = state.split.activePane === 0 ? 1 : 0
  const nextPaneIds: [string, string] = [rightId, leftId]
  return {
    ...state,
    activeTabId: nextPaneIds[nextActivePane],
    split: {
      ...state.split,
      paneTabIds: nextPaneIds,
      activePane: nextActivePane,
    },
  }
}

export function focusSplitPane(
  state: NotebookTabsState,
  paneIndex: 0 | 1,
): NotebookTabsState {
  if (!state.split) return state
  const targetId = state.split.paneTabIds[paneIndex]
  if (
    state.split.activePane === paneIndex &&
    state.activeTabId === targetId
  ) {
    return state
  }
  return {
    ...state,
    activeTabId: targetId,
    recentTabIds: touchRecentTabIds(state.recentTabIds, state.tabs, targetId),
    split: {
      ...state.split,
      activePane: paneIndex,
    },
  }
}

export function setSplitDirection(
  state: NotebookTabsState,
  direction: SplitDirection,
): NotebookTabsState {
  if (!state.split || state.split.direction === direction) return state
  return {
    ...state,
    split: {
      ...state.split,
      direction,
    },
  }
}

export function toggleSplitDirection(
  state: NotebookTabsState,
): NotebookTabsState {
  if (!state.split) return state
  return setSplitDirection(
    state,
    state.split.direction === "horizontal" ? "vertical" : "horizontal",
  )
}

export function setSplitRatio(
  state: NotebookTabsState,
  ratio: number,
  bounds?: { minRatio: number; maxRatio: number },
): NotebookTabsState {
  if (!state.split) return state
  const nextRatio = clampSplitRatio(
    ratio,
    bounds?.minRatio ?? MIN_SPLIT_RATIO,
    bounds?.maxRatio ?? MAX_SPLIT_RATIO,
  )
  if (nextRatio === state.split.ratio) return state
  return {
    ...state,
    split: {
      ...state.split,
      ratio: nextRatio,
    },
  }
}

export function replaceSplitPaneTab(
  state: NotebookTabsState,
  paneIndex: 0 | 1,
  tabId: string,
): NotebookTabsState {
  if (!state.split) return state
  if (!state.tabs.some((tab) => tab.id === tabId)) return state

  const otherPane: 0 | 1 = paneIndex === 0 ? 1 : 0
  if (state.split.paneTabIds[paneIndex] === tabId) {
    return focusSplitPane(state, paneIndex)
  }
  if (state.split.paneTabIds[otherPane] === tabId) {
    const [p0, p1] = state.split.paneTabIds
    const swapped: [string, string] = [p1, p0]
    return {
      ...state,
      activeTabId: tabId,
      recentTabIds: touchRecentTabIds(state.recentTabIds, state.tabs, tabId),
      split: {
        ...state.split,
        paneTabIds: swapped,
        activePane: paneIndex,
      },
    }
  }

  const nextPaneIds: [string, string] =
    paneIndex === 0
      ? [tabId, state.split.paneTabIds[1]]
      : [state.split.paneTabIds[0], tabId]

  return {
    ...state,
    activeTabId: tabId,
    recentTabIds: touchRecentTabIds(state.recentTabIds, state.tabs, tabId),
    split: {
      ...state.split,
      paneTabIds: nextPaneIds,
      activePane: paneIndex,
    },
  }
}

export function exitSplitMode(
  state: NotebookTabsState,
  focusPane?: 0 | 1,
): NotebookTabsState {
  if (!state.split) return state
  const targetPane = focusPane ?? state.split.activePane
  const targetId = state.split.paneTabIds[targetPane]
  const exists = state.tabs.some((tab) => tab.id === targetId)
  const fallbackId = exists ? targetId : (state.tabs[0]?.id ?? null)
  return {
    ...state,
    activeTabId: fallbackId,
    recentTabIds: touchRecentTabIds(state.recentTabIds, state.tabs, fallbackId),
    split: null,
  }
}

export function directionFromSnapEdge(edge: WorkspaceSnapEdge): SplitDirection {
  return edge === "left" || edge === "right" ? "horizontal" : "vertical"
}

export function paneFromSnapEdge(edge: WorkspaceSnapEdge): 0 | 1 {
  return edge === "left" || edge === "top" ? 0 : 1
}

export type SplitDropResolution =
  | { type: "noop" }
  | { type: "applied"; state: NotebookTabsState }
  | {
      type: "open-picker"
      anchorTabId: string
      anchorPane: 0 | 1
      direction: SplitDirection
    }

export function applySplitDropIntent(
  state: NotebookTabsState,
  drop: WorkspaceTabDrop,
): SplitDropResolution {
  if (!state.notebookId || drop.notebookId !== state.notebookId) {
    return { type: "noop" }
  }
  const hasTab = state.tabs.some((tab) => tab.id === drop.tabId)
  if (!hasTab) {
    return { type: "noop" }
  }

  if (drop.kind === "reorder") {
    const next = reorderTab(state, {
      tabId: drop.tabId,
      targetTabId: drop.targetTabId,
      placement: drop.placement,
    })
    return next === state ? { type: "noop" } : { type: "applied", state: next }
  }

  // drop.kind === "snap"
  const direction = directionFromSnapEdge(drop.edge)
  const edgePane = paneFromSnapEdge(drop.edge)

  if (!state.split) {
    const currentActiveId = state.activeTabId
    if (!currentActiveId || drop.tabId === currentActiveId) {
      return {
        type: "open-picker",
        anchorTabId: drop.tabId,
        anchorPane: edgePane,
        direction,
      }
    }
    const next = enterSplitMode(state, {
      anchorTabId: currentActiveId,
      otherTabId: drop.tabId,
      direction,
      anchorPane: edgePane === 0 ? 1 : 0,
      activePane: edgePane,
    })
    return next === state ? { type: "noop" } : { type: "applied", state: next }
  }

  // Already in split mode
  const targetPane: 0 | 1 =
    drop.targetPane === 0 || drop.targetPane === 1 ? drop.targetPane : edgePane
  const [p0, p1] = state.split.paneTabIds
  const otherPane: 0 | 1 = targetPane === 0 ? 1 : 0

  if (drop.tabId === (targetPane === 0 ? p0 : p1)) {
    const next = focusSplitPane(state, targetPane)
    return next === state ? { type: "noop" } : { type: "applied", state: next }
  }

  if (drop.tabId === (otherPane === 0 ? p0 : p1)) {
    const next = swapSplitPanes(state)
    return next === state ? { type: "noop" } : { type: "applied", state: next }
  }

  const next = replaceSplitPaneTab(state, targetPane, drop.tabId)
  return next === state ? { type: "noop" } : { type: "applied", state: next }
}

export type SplitPickerChoice =
  | { kind: "existing-tab"; tabId: string }
  | { kind: "tab-input"; input: WorkspaceCenterTabInput }

export function commitEnterSplitWithSelection(
  state: NotebookTabsState,
  params: {
    anchorTabId: string
    anchorPane?: 0 | 1
    direction: SplitDirection
    selection: SplitPickerChoice
  },
): NotebookTabsState {
  const { anchorTabId, anchorPane = 0, direction, selection } = params
  if (!state.tabs.some((tab) => tab.id === anchorTabId)) {
    return state
  }

  if (selection.kind === "existing-tab") {
    return enterSplitMode(state, {
      anchorTabId,
      otherTabId: selection.tabId,
      direction,
      anchorPane,
      activePane: anchorPane === 0 ? 1 : 0,
    })
  }

  const input = selection.input
  if (input.notebookId !== state.notebookId || input.id === anchorTabId) {
    return state
  }

  const existing = state.tabs.find((tab) => tab.id === input.id)
  if (existing) {
    return enterSplitMode(state, {
      anchorTabId,
      otherTabId: existing.id,
      direction,
      anchorPane,
      activePane: anchorPane === 0 ? 1 : 0,
    })
  }

  const targetSlot = getTabSlot(input.kind)
  const preview = input.kind !== "studio"
  const newTab: WorkspaceCenterTab = { ...input, pinned: false, preview }
  const reusable = state.tabs.filter(
    (tab) =>
      preview && tab.preview &&
      !tab.pinned &&
      getTabSlot(tab.kind) === targetSlot &&
      tab.id !== anchorTabId,
  )

  let nextTabs: WorkspaceCenterTab[]
  if (reusable.length > 0) {
    let replaceId: string = reusable[reusable.length - 1].id
    for (let i = state.recentTabIds.length - 1; i >= 0; i -= 1) {
      const candidateId = state.recentTabIds[i]
      if (reusable.some((tab) => tab.id === candidateId)) {
        replaceId = candidateId
        break
      }
    }
    const extraIds = new Set(
      reusable.filter((tab) => tab.id !== replaceId).map((tab) => tab.id),
    )
    nextTabs = []
    for (const tab of state.tabs) {
      if (tab.id === replaceId) {
        nextTabs.push(newTab)
      } else if (!extraIds.has(tab.id)) {
        nextTabs.push(tab)
      }
    }
  } else {
    nextTabs = [...state.tabs, newTab]
  }

  return enterSplitMode(
    {
      ...state,
      tabs: nextTabs,
    },
    {
      anchorTabId,
      otherTabId: newTab.id,
      direction,
      anchorPane,
      activePane: anchorPane === 0 ? 1 : 0,
    },
  )
}

export function commitReplaceSplitPaneWithSelection(
  state: NotebookTabsState,
  params: {
    targetPane: 0 | 1
    selection: SplitPickerChoice
  },
): NotebookTabsState {
  if (!state.split) return state
  const { targetPane, selection } = params
  const focused = focusSplitPane(state, targetPane)

  if (selection.kind === "existing-tab") {
    return replaceSplitPaneTab(focused, targetPane, selection.tabId)
  }

  const input = selection.input
  if (input.notebookId !== focused.notebookId) return state
  const otherPane: 0 | 1 = targetPane === 0 ? 1 : 0
  if (focused.split && focused.split.paneTabIds[otherPane] === input.id) {
    return replaceSplitPaneTab(focused, targetPane, input.id)
  }
  return input.kind === "studio" ? openRegularTab(focused, input) : openEphemeralTab(focused, input)
}
