import { describe, expect, test } from "vitest"
import {
  contrastRatio,
  CUSTOM_ACCENT_SWATCHES,
  deriveCustomAccentTokens,
  normalizeHexColor,
  parseHexRgb,
  rgbToOklch,
} from "./accentColor"
import {
  clampPaneWidths,
  clampReadingSize,
  clampReadingSpacing,
  clampUiScalePercent,
  DEFAULT_CUSTOM_ACCENT_HEX,
  DEFAULT_LEFT_WIDTH,
  DEFAULT_PREFERENCES,
  DEFAULT_READING_WIDTH,
  DEFAULT_RIGHT_WIDTH,
  DEFAULT_UI_SCALE,
  getCompactBreakpointPx,
  getReadingWidthCssVars,
  loadPreferences,
  MAX_READING_SIZE,
  MAX_READING_SPACING,
  MAX_UI_SCALE,
  MIN_LEFT_WIDTH,
  MIN_READING_SIZE,
  MIN_READING_SPACING,
  MIN_RIGHT_WIDTH,
  MIN_UI_SCALE,
  normalizeUiScale,
  percentToUiScale,
  PREFERENCES_STORAGE_KEY,
  sanitizePreferences,
  savePreferences,
  uiScaleToPercent,
} from "./preferences"
import {
  buildCourseStudioItems,
  parseStudioDragPayload,
  serializeStudioDragPayload,
} from "./studio/studioModel"
import {
  closeTab,
  conversationTabId,
  createEmptyNotebookTabs,
  extractPinnedTabRefs,
  focusTab,
  hydratePinnedTabsForNotebook,
  loadPersistedPinnedTabs,
  openEphemeralTab,
  PINNED_TABS_STORAGE_KEY,
  pinOrOpenPinnedTab,
  pinTabById,
  sanitizePersistedPinnedTabs,
  savePersistedPinnedTabs,
  sourceTabId,
  studioTabId,
} from "./tabs/tabModel"

describe("workspace preferences and width clamping", () => {
  test("sanitizes corrupt or partial Round 1 & Round 2 preferences cleanly", () => {
    expect(sanitizePreferences(null)).toEqual(DEFAULT_PREFERENCES)
    expect(
      sanitizePreferences({
        leftWidth: 9999,
        rightWidth: -10,
        leftCollapsed: "yes",
        rightCollapsed: true,
        themeMode: "sepia",
        accentColor: "purple",
      }),
    ).toEqual({
      ...DEFAULT_PREFERENCES,
      leftWidth: 420,
      rightWidth: MIN_RIGHT_WIDTH,
      leftCollapsed: false,
      rightCollapsed: true,
      themeMode: "light",
      accentColor: "purple",
      customAccentHex: DEFAULT_CUSTOM_ACCENT_HEX,
      uiScale: 1,
      readingWidth: DEFAULT_READING_WIDTH,
      forgeNewTab: true,
    })

    // Corrupt customAccentHex falls back safely without leaking unvalidated CSS
    expect(
      sanitizePreferences({
        accentColor: "custom",
        customAccentHex: "javascript:alert(1)",
        uiScale: 2.5,
      }),
    ).toEqual({
      ...DEFAULT_PREFERENCES,
      accentColor: "green",
      customAccentHex: DEFAULT_CUSTOM_ACCENT_HEX,
      uiScale: 1,
    })

    // Valid custom hex + scale persist cleanly
    expect(
      sanitizePreferences({
        themeMode: "dark",
        accentColor: "custom",
        customAccentHex: "  #2B6CB0 ",
        uiScale: 1.3,
      }),
    ).toEqual({
      ...DEFAULT_PREFERENCES,
      themeMode: "dark",
      accentColor: "custom",
      customAccentHex: "#2b6cb0",
      uiScale: 1.3,
    })
  })

  test("keeps existing accents and validates reading and grading settings independently", () => {
    expect(sanitizePreferences({})).toMatchObject({
      accentColor: "green",
      instantGrade: true,
      readingSize: 17.5,
      readingSpacing: 1.8,
    })
    expect(sanitizePreferences({ accentColor: "blue", readingPaper: "bad", readingSize: 80,
      readingSpacing: null, instantGrade: "false" })).toEqual({ ...DEFAULT_PREFERENCES, accentColor: "blue" })
    // Legacy saved values stay 100% compatible without jumping
    const legacy = { ...DEFAULT_PREFERENCES, themeMode: "system", readingPaper: "warm",
      readingSize: 21.5, readingSpacing: 2.1, instantGrade: false }
    expect(sanitizePreferences(legacy)).toEqual(legacy)
    // Expanded boundaries accept [10, 36] px and [1.1, 3.0] line-height
    expect(sanitizePreferences({ readingSize: MIN_READING_SIZE, readingSpacing: MIN_READING_SPACING })).toMatchObject({
      readingSize: 10,
      readingSpacing: 1.1,
    })
    expect(sanitizePreferences({ readingSize: MAX_READING_SIZE, readingSpacing: MAX_READING_SPACING })).toMatchObject({
      readingSize: 36,
      readingSpacing: 3,
    })
    expect(sanitizePreferences({ readingSize: 12.5, readingSpacing: 2.65 })).toMatchObject({
      readingSize: 12.5,
      readingSpacing: 2.65,
    })
    // Out-of-range and non-finite values fall back safely to defaults
    expect(sanitizePreferences({ readingSize: 9.9, readingSpacing: 1.09 })).toMatchObject({
      readingSize: 17.5,
      readingSpacing: 1.8,
    })
    expect(sanitizePreferences({ readingSize: 36.1, readingSpacing: 3.01 })).toMatchObject({
      readingSize: 17.5,
      readingSpacing: 1.8,
    })
    expect(sanitizePreferences({ readingSize: Number.NaN, readingSpacing: Number.POSITIVE_INFINITY })).toMatchObject({
      readingSize: 17.5,
      readingSpacing: 1.8,
    })
    // Clamp helpers normalize precision and boundaries
    expect(clampReadingSize(5)).toBe(10)
    expect(clampReadingSize(99)).toBe(36)
    expect(clampReadingSize(24.36)).toBe(24.4)
    expect(clampReadingSize(Number.NaN)).toBe(17.5)
    expect(clampReadingSpacing(0.5)).toBe(1.1)
    expect(clampReadingSpacing(5)).toBe(3)
    expect(clampReadingSpacing(1.654)).toBe(1.65)
    expect(clampReadingSpacing(Number.POSITIVE_INFINITY)).toBe(1.8)
  })

  test("fault-tolerant load/save handles malformed JSON and storage errors", () => {
    const store = new Map<string, string>()
    const memoryStorage = {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => {
        store.set(key, value)
      },
    }

    store.set(PREFERENCES_STORAGE_KEY, "{not-valid-json")
    expect(loadPreferences(memoryStorage)).toEqual(DEFAULT_PREFERENCES)

    const custom = {
      ...DEFAULT_PREFERENCES,
      leftWidth: 300,
      rightWidth: 320,
      leftCollapsed: true,
      rightCollapsed: false,
      themeMode: "dark" as const,
      accentColor: "custom" as const,
      customAccentHex: "#2563eb",
      uiScale: 1.15 as const,
      readingWidth: "wide" as const,
      forgeNewTab: true,
    }
    savePreferences(custom, memoryStorage)
    expect(loadPreferences(memoryStorage)).toEqual(custom)
    savePreferences({ ...custom, forgeNewTab: false }, memoryStorage)
    expect(loadPreferences(memoryStorage).forgeNewTab).toBe(false)

    const throwingStorage = {
      getItem: () => {
        throw new Error("denied")
      },
      setItem: () => {
        throw new Error("quota")
      },
    }
    expect(loadPreferences(throwingStorage)).toEqual(DEFAULT_PREFERENCES)
    expect(() => savePreferences(custom, throwingStorage)).not.toThrow()
  })

  test("clampPaneWidths protects center minimum width and scales thresholds cleanly", () => {
    const wide = clampPaneWidths({
      leftWidth: DEFAULT_LEFT_WIDTH,
      rightWidth: DEFAULT_RIGHT_WIDTH,
      leftCollapsed: false,
      rightCollapsed: false,
      containerWidth: 1440,
    })
    expect(wide.leftWidth).toBe(DEFAULT_LEFT_WIDTH)
    expect(wide.rightWidth).toBe(DEFAULT_RIGHT_WIDTH)

    const tight = clampPaneWidths({
      leftWidth: 400,
      rightWidth: 400,
      leftCollapsed: false,
      rightCollapsed: false,
      containerWidth: 960,
    })
    expect(960 - tight.leftWidth - tight.rightWidth).toBeGreaterThanOrEqual(340)

    const collapsed = clampPaneWidths({
      leftWidth: 310,
      rightWidth: 330,
      leftCollapsed: true,
      rightCollapsed: false,
      containerWidth: 960,
    })
    expect(collapsed.leftWidth).toBe(310)
    expect(collapsed.rightWidth).toBe(330)

    // At 130% scale, pane widths and compact breakpoint scale consistently without overflow
    expect(getCompactBreakpointPx(1)).toBe(960)
    expect(getCompactBreakpointPx(1.3)).toBe(1248)
    const scaled = clampPaneWidths({
      leftWidth: DEFAULT_LEFT_WIDTH,
      rightWidth: DEFAULT_RIGHT_WIDTH,
      leftCollapsed: false,
      rightCollapsed: false,
      containerWidth: 1024,
      uiScale: 1.3,
    })
    expect(1024 - scaled.leftWidth - scaled.rightWidth).toBeGreaterThanOrEqual(364)

    // Continuous 50%..200% scale bounds & clamping at extreme scales
    expect(getCompactBreakpointPx(0.5)).toBe(768)
    expect(getCompactBreakpointPx(2)).toBe(1920)

    const minScaled = clampPaneWidths({
      leftWidth: DEFAULT_LEFT_WIDTH,
      rightWidth: DEFAULT_RIGHT_WIDTH,
      leftCollapsed: false,
      rightCollapsed: false,
      containerWidth: 768,
      uiScale: 0.5,
    })
    expect(768 - minScaled.leftWidth - minScaled.rightWidth).toBeGreaterThanOrEqual(190)

    const maxScaled = clampPaneWidths({
      leftWidth: DEFAULT_LEFT_WIDTH,
      rightWidth: DEFAULT_RIGHT_WIDTH,
      leftCollapsed: false,
      rightCollapsed: false,
      containerWidth: 1536,
      uiScale: 2,
    })
    expect(1536 - maxScaled.leftWidth - maxScaled.rightWidth).toBeGreaterThanOrEqual(560)
  })

  test("supports continuous 50%-200% 1% steps while preserving previous valid values", () => {
    expect(MIN_UI_SCALE).toBe(0.5)
    expect(MAX_UI_SCALE).toBe(2)
    expect(DEFAULT_UI_SCALE).toBe(1)

    // Previous discrete preset multipliers and arbitrary 1% multipliers remain valid
    for (const valid of [0.5, 0.57, 0.85, 1, 1.15, 1.3, 1.47, 2]) {
      expect(normalizeUiScale(valid)).toBe(valid)
      expect(sanitizePreferences({ uiScale: valid }).uiScale).toBe(valid)
    }

    // Floating-point noise within [0.5, 2] snaps cleanly to 0.01 grid
    expect(normalizeUiScale(1.1499999999999999)).toBe(1.15)
    expect(normalizeUiScale(0.5700000000000001)).toBe(0.57)
    expect(uiScaleToPercent(0.57)).toBe(57)
    expect(percentToUiScale(57)).toBe(0.57)
    expect(clampUiScalePercent(42)).toBe(50)
    expect(clampUiScalePercent(250)).toBe(200)
    expect(clampUiScalePercent(Number.NaN)).toBe(100)

    // Out-of-range or corrupt persisted values fall back to default 1
    for (const invalid of [0.49, 0, -1, 2.01, 2.5, Number.NaN, Infinity, "1.3", null]) {
      expect(normalizeUiScale(invalid)).toBe(1)
      expect(sanitizePreferences({ uiScale: invalid }).uiScale).toBe(1)
    }

    // Reading width sanitization & CSS variable mapping
    expect(sanitizePreferences({ readingWidth: "wide" }).readingWidth).toBe("wide")
    expect(sanitizePreferences({ readingWidth: "full" }).readingWidth).toBe("full")
    expect(sanitizePreferences({ readingWidth: "ultra" }).readingWidth).toBe("standard")
    expect(getReadingWidthCssVars("standard")["--sn-reading-max-width"]).toBe("860px")
    expect(getReadingWidthCssVars("wide")["--sn-reading-max-width"]).toBe("1160px")
    expect(getReadingWidthCssVars("full")["--sn-reading-max-width"]).toBe("100%")
    expect(getReadingWidthCssVars("full")["--sn-chat-max-width"]).toBe("100%")
  })
})

describe("custom accent contrast tokens", () => {
  test("normalizes #RRGGBB strictly and rejects invalid CSS values", () => {
    expect(normalizeHexColor("#AABBCC")).toBe("#aabbcc")
    expect(normalizeHexColor(" 145C52 ")).toBe("#145c52")
    expect(normalizeHexColor("#fff")).toBeNull()
    expect(normalizeHexColor("red")).toBeNull()
    expect(normalizeHexColor("#12345g")).toBeNull()
  })

  test("guarantees readable contrast across extreme light/dark inputs in both modes", () => {
    const samples = ["#ffffff", "#ffff00", "#000000", "#0f172a", "#ec4899", "#145c52"]
    const lightCanvas = parseHexRgb("#fafbfa")!
    const lightRail = parseHexRgb("#f1f3f2")!
    const darkCanvas = parseHexRgb("#1f1f1f")!
    const darkElevated = parseHexRgb("#252526")!

    for (const hex of samples) {
      const lightTokens = deriveCustomAccentTokens(hex, "light")
      const lightAccent = parseHexRgb(lightTokens.accent)!
      const lightFill = parseHexRgb(lightTokens.accentFill)!
      const lightInk = parseHexRgb(lightTokens.accentInk)!
      expect(contrastRatio(lightAccent, lightCanvas)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(lightAccent, lightRail)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(lightFill, lightCanvas)).toBeGreaterThanOrEqual(3.0)
      expect(contrastRatio(lightFill, lightInk)).toBeGreaterThanOrEqual(4.5)

      const darkTokens = deriveCustomAccentTokens(hex, "dark")
      const darkAccent = parseHexRgb(darkTokens.accent)!
      const darkFill = parseHexRgb(darkTokens.accentFill)!
      const darkInk = parseHexRgb(darkTokens.accentInk)!
      expect(contrastRatio(darkAccent, darkCanvas)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(darkAccent, darkElevated)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(darkFill, darkElevated)).toBeGreaterThanOrEqual(3.0)
      expect(contrastRatio(darkFill, darkInk)).toBeGreaterThanOrEqual(4.5)
    }
  })

  test("OKLCH dark derivation preserves hue, white button ink for all 6 official presets, and dark ink for bright yellow", () => {
    const darkRail = parseHexRgb("#181818")!
    const darkCanvas = parseHexRgb("#1f1f1f")!
    const darkElevated = parseHexRgb("#252526")!
    const hueDistance = (a: number, b: number) => {
      const diff = Math.abs(a - b) % 360
      return Math.min(diff, 360 - diff)
    }

    for (const preset of CUSTOM_ACCENT_SWATCHES) {
      const baseRgb = parseHexRgb(preset.hex)!
      const baseLch = rgbToOklch(baseRgb)
      const tokens = deriveCustomAccentTokens(preset.hex, "dark")
      const accentRgb = parseHexRgb(tokens.accent)!
      const fillRgb = parseHexRgb(tokens.accentFill)!
      const hoverRgb = parseHexRgb(tokens.accentFillHover)!
      const softRgb = parseHexRgb(tokens.accentSoft)!
      const inkRgb = parseHexRgb(tokens.accentInk)!

      // All 6 medium/dark official presets must keep rich saturated fills with #ffffff ink (never bleached!)
      expect(tokens.accentInk).toBe("#ffffff")
      expect(contrastRatio(accentRgb, darkRail)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(accentRgb, darkCanvas)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(accentRgb, darkElevated)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(accentRgb, softRgb)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(fillRgb, inkRgb)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(hoverRgb, inkRgb)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(fillRgb, darkElevated)).toBeGreaterThanOrEqual(3.0)

      // Strict OKLCH hue preservation (no crimson->pink washout or blue->purple drift)
      if (baseLch.C >= 0.015) {
        const accentLch = rgbToOklch(accentRgb)
        const fillLch = rgbToOklch(fillRgb)
        expect(hueDistance(baseLch.H, accentLch.H)).toBeLessThanOrEqual(3.0)
        expect(hueDistance(baseLch.H, fillLch.H)).toBeLessThanOrEqual(3.0)
      }
    }

    // Inherently bright yellow / cyan colors naturally use dark ink (#111518) with high readability
    for (const brightHex of ["#facc15", "#67e8f9"]) {
      const tokens = deriveCustomAccentTokens(brightHex, "dark")
      const fillRgb = parseHexRgb(tokens.accentFill)!
      const hoverRgb = parseHexRgb(tokens.accentFillHover)!
      const inkRgb = parseHexRgb(tokens.accentInk)!
      expect(tokens.accentInk).toBe("#111518")
      expect(contrastRatio(fillRgb, inkRgb)).toBeGreaterThanOrEqual(4.5)
      expect(contrastRatio(hoverRgb, inkRgb)).toBeGreaterThanOrEqual(4.5)
    }
  })
})

describe("dual-slot ephemeral & pinned browser tab model", () => {
  test("maintains at most one ephemeral source slot and one ephemeral feature slot per course", () => {
    let state = createEmptyNotebookTabs("nb-1")

    // Single-clicking multiple sources replaces the single source ephemeral slot
    state = openEphemeralTab(state, {
      id: sourceTabId("s1"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s1",
      sourceKind: "pdf",
      title: "a.pdf",
      closable: true,
    })
    state = openEphemeralTab(state, {
      id: sourceTabId("s2"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s2",
      sourceKind: "image",
      title: "b.png",
      closable: true,
    })
    expect(state.tabs.map((t) => t.id)).toEqual(["source:s2"])
    expect(state.tabs[0]?.pinned).toBe(false)

    // Double-click promotes ephemeral s2 to pinned without duplicating
    state = pinOrOpenPinnedTab(state, {
      id: sourceTabId("s2"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s2",
      sourceKind: "image",
      title: "b.png",
      closable: true,
    })
    expect(state.tabs.map((t) => `${t.id}:${t.pinned}`)).toEqual(["source:s2:true"])

    // Single-clicking s3 opens in new source ephemeral slot while keeping pinned s2
    state = openEphemeralTab(state, {
      id: sourceTabId("s3"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s3",
      sourceKind: "markdown",
      title: "c.md",
      closable: true,
    })
    expect(state.tabs.map((t) => `${t.id}:${t.pinned}`)).toEqual([
      "source:s2:true",
      "source:s3:false",
    ])

    // Single-clicking already-pinned s2 focuses s2 without replacing ephemeral s3
    state = openEphemeralTab(state, {
      id: sourceTabId("s2"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s2",
      sourceKind: "image",
      title: "b.png",
      closable: true,
    })
    expect(state.activeTabId).toBe("source:s2")
    expect(state.tabs.map((t) => t.id)).toEqual(["source:s2", "source:s3"])

    // Feature slot is shared across notes & studio; conversation has its own ephemeral slot
    state = openEphemeralTab(state, {
      id: "notes",
      kind: "notes",
      notebookId: "nb-1",
      title: "笔记",
      closable: true,
    })
    state = openEphemeralTab(state, {
      id: conversationTabId("c1"),
      kind: "conversation",
      notebookId: "nb-1",
      conversationId: "c1",
      title: "会话 A",
      closable: true,
    })
    state = openEphemeralTab(state, {
      id: studioTabId("course-overview"),
      kind: "studio",
      notebookId: "nb-1",
      studioItemId: "course-overview",
      studioKind: "course-overview",
      title: "课程概览",
      closable: true,
    })
    expect(state.tabs.map((t) => `${t.id}:${t.pinned}`)).toEqual([
      "source:s2:true",
      "source:s3:false",
      "studio:course-overview:false",
      "conv:c1:false",
    ])

    // Opening another conversation replaces ONLY the ephemeral conversation slot
    state = openEphemeralTab(state, {
      id: conversationTabId("c2"),
      kind: "conversation",
      notebookId: "nb-1",
      conversationId: "c2",
      title: "会话 B",
      closable: true,
    })
    expect(state.tabs.map((t) => `${t.id}:${t.pinned}`)).toEqual([
      "source:s2:true",
      "source:s3:false",
      "studio:course-overview:false",
      "conv:c2:false",
    ])

    // Pin via tab menu id & reject cross-course tabs
    state = pinTabById(state, "studio:course-overview")
    expect(state.tabs.find((t) => t.id === "studio:course-overview")?.pinned).toBe(true)

    const unchanged = openEphemeralTab(state, {
      id: studioTabId("workspace-status"),
      kind: "studio",
      notebookId: "nb-other",
      studioItemId: "workspace-status",
      studioKind: "workspace-status",
      title: "工作区状态",
      closable: true,
    })
    expect(unchanged).toBe(state)

    // Focus and close selects most-recently-used tab cleanly
    state = focusTab(state, "source:s3")
    state = closeTab(state, "source:s3")
    expect(state.activeTabId).toBe("studio:course-overview")
    state = closeTab(state, "studio:course-overview")
    expect(state.activeTabId).toBe("conv:c2")
    state = closeTab(state, "conv:c2")
    expect(state.activeTabId).toBe("source:s2")
  })

  test("persists only pinned IDs/types in order without content and sanitizes corrupt storage", () => {
    const notebook = {
      id: "nb-1",
      title: "经济学",
      description: "",
      archived: false,
      created_at: "2026-11-25T08:00:00Z",
      updated_at: "2026-11-25T09:00:00Z",
    }
    const studioItems = buildCourseStudioItems(notebook)

    let state = createEmptyNotebookTabs("nb-1")
    state = pinOrOpenPinnedTab(state, {
      id: sourceTabId("s1"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s1",
      sourceKind: "pdf",
      title: "秘密教材.pdf",
      closable: true,
    })
    state = openEphemeralTab(state, {
      id: sourceTabId("s-temp"),
      kind: "source",
      notebookId: "nb-1",
      sourceId: "s-temp",
      sourceKind: "text",
      title: "临时文件.txt",
      closable: true,
    })
    state = pinOrOpenPinnedTab(state, {
      id: "notes",
      kind: "notes",
      notebookId: "nb-1",
      title: "笔记",
      closable: true,
    })
    state = pinOrOpenPinnedTab(state, {
      id: conversationTabId("c1"),
      kind: "conversation",
      notebookId: "nb-1",
      conversationId: "c1",
      title: "私有会话内容",
      closable: true,
    })

    const refs = extractPinnedTabRefs(state.tabs)
    expect(refs).toEqual([
      { kind: "source", sourceId: "s1" },
      { kind: "notes" },
      { kind: "conversation", conversationId: "c1" },
    ])
    expect(JSON.stringify(refs)).not.toContain("秘密教材")
    expect(JSON.stringify(refs)).not.toContain("临时文件")
    expect(JSON.stringify(refs)).not.toContain("私有会话内容")

    const store = new Map<string, string>()
    const memStorage = {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => {
        store.set(k, v)
      },
    }
    savePersistedPinnedTabs({ "nb-1": refs }, memStorage)
    expect(loadPersistedPinnedTabs(memStorage)).toEqual({ "nb-1": refs })

    const hydrated = hydratePinnedTabsForNotebook({
      notebookId: "nb-1",
      notebookArchived: false,
      refs,
      studioItems,
    })
    // Safe placeholder titles until backend metadata verifies/populates
    expect(hydrated.tabs.map((t) => ({ id: t.id, title: t.title, pinned: t.pinned }))).toEqual([
      { id: "source:s1", title: "资料阅读", pinned: true },
      { id: "notes", title: "笔记", pinned: true },
      { id: "conv:c1", title: "会话记录", pinned: true },
    ])

    // Corrupt entries and invalid studio item ids are rejected safely
    expect(
      sanitizePersistedPinnedTabs({
        "nb-1": [
          { kind: "source", sourceId: "" },
          { kind: "unknown" },
          { kind: "studio", studioItemId: "course-overview" },
          { kind: "studio", studioItemId: "course-overview" },
        ],
        "": [{ kind: "notes" }],
      }),
    ).toEqual({
      "nb-1": [{ kind: "studio", studioItemId: "course-overview" }],
    })

    store.set(PINNED_TABS_STORAGE_KEY, "{corrupt")
    expect(loadPersistedPinnedTabs(memStorage)).toEqual({})
  })
})

describe("studio item model and drag payload validation", () => {
  const notebook = {
    id: "nb-1",
    title: "西方经济学",
    description: "教材导读",
    archived: false,
    created_at: "2026-11-25T08:00:00Z",
    updated_at: "2026-11-25T09:00:00Z",
  }

  test("builds course-scoped studio items and validates drag payloads strictly", () => {
    expect(buildCourseStudioItems(null)).toEqual([])
    expect(buildCourseStudioItems({ ...notebook, archived: true })).toEqual([])

    const items = buildCourseStudioItems(notebook)
    expect(items.map((item) => item.id)).toEqual([
      "exam-paper",
      "quiz",
      "mistakes",
      "flashcards",
      "report",
      "mindmap",
      "interactive-html",
      "slides",
      "audio",
      "study-book",
      "bookmarks",
      "analytics",
      "course-memories",
      "course-overview",
      "workspace-status",
      "forge-library",
    ])
    expect(items.every((item) => item.notebookId === "nb-1")).toBe(true)

    const payload = serializeStudioDragPayload(items[0])
    expect(parseStudioDragPayload(payload, "nb-1", items)?.id).toBe(
      "exam-paper",
    )

    // Cross-course or unknown/malformed payloads are rejected
    expect(parseStudioDragPayload(payload, "nb-2", items)).toBeNull()
    expect(
      parseStudioDragPayload(
        JSON.stringify({ notebookId: "nb-1", itemId: "fake-quiz" }),
        "nb-1",
        items,
      ),
    ).toBeNull()
    expect(parseStudioDragPayload("plain external text", "nb-1", items)).toBeNull()
  })
})
