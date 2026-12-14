// @vitest-environment jsdom
import { beforeEach, describe, expect, it } from "vitest"
import {
  BOOK_SPREAD_MIN_WIDTH,
  BOOK_TURN_SPEED_MS,
  DEFAULT_BOOK_READER_PREFS,
  computeBookPageMetrics,
  computePageCountFromScrollWidth,
  formatPageIndicator,
  loadBookChapterPageProgress,
  loadBookReaderPrefs,
  resolveEffectiveBookLayout,
  saveBookChapterPageProgress,
  saveBookReaderPrefs,
  snapPageToSpread,
} from "./bookPagination"

describe("bookPagination engine & preferences", () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it("loads defaults and persists layout, effect, and speed preferences safely", () => {
    expect(loadBookReaderPrefs()).toEqual(DEFAULT_BOOK_READER_PREFS)
    expect(DEFAULT_BOOK_READER_PREFS).toEqual({
      layout: "single",
      effect: "cover",
      speed: "standard",
    })
    expect(BOOK_TURN_SPEED_MS).toEqual({ fast: 160, standard: 260, slow: 380 })

    saveBookReaderPrefs({ layout: "spread", effect: "flip3d", speed: "slow" })
    expect(loadBookReaderPrefs()).toEqual({
      layout: "spread",
      effect: "flip3d",
      speed: "slow",
    })

    // Corrupted JSON falls back cleanly
    window.localStorage.setItem("examnotebook.studyBook.readerPrefs.v1", "{bad-json")
    expect(loadBookReaderPrefs()).toEqual(DEFAULT_BOOK_READER_PREFS)
  })

  it("persists and restores per-chapter page progress", () => {
    expect(loadBookChapterPageProgress("b1", "ch1")).toBeNull()
    saveBookChapterPageProgress("b1", "ch1", 3, 12)
    const loaded = loadBookChapterPageProgress("b1", "ch1")
    expect(loaded).not.toBeNull()
    expect(loaded!.pageIndex).toBe(3)
    expect(loaded!.ratio).toBeCloseTo(3 / 11, 4)
  })

  it("auto-downgrades double-page spread to single page below 980px and restores above", () => {
    expect(resolveEffectiveBookLayout("spread", BOOK_SPREAD_MIN_WIDTH - 1)).toBe("single")
    expect(resolveEffectiveBookLayout("spread", 820)).toBe("single")
    expect(resolveEffectiveBookLayout("spread", BOOK_SPREAD_MIN_WIDTH)).toBe("spread")
    expect(resolveEffectiveBookLayout("spread", 1400)).toBe("spread")
    expect(resolveEffectiveBookLayout("single", 1800)).toBe("single")
    expect(resolveEffectiveBookLayout("scroll", 1800)).toBe("scroll")
  })

  it("computes pixel-exact column metrics without sub-pixel drift", () => {
    const single = computeBookPageMetrics("single", 1200, 800)
    expect(single.pagesPerView).toBe(1)
    expect(single.columnWidth).toBe(single.viewportWidth)
    expect(single.turnStep).toBe(single.colStep)
    expect(single.sheetWidth).toBe(single.viewportWidth + single.padX * 2)

    const spread = computeBookPageMetrics("spread", 1600, 900)
    expect(spread.pagesPerView).toBe(2)
    expect(spread.columnWidth * 2 + spread.columnGap).toBe(spread.viewportWidth)
    expect(spread.turnStep).toBe(spread.colStep * 2)
    expect(spread.sheetWidth).toBe(spread.viewportWidth + spread.padX * 2)
  })

  it("calculates accurate page counts from multi-column scrollWidth", () => {
    // Single page: C=680, G=48, step=728
    expect(computePageCountFromScrollWidth(680, 680, 48, 1)).toBe(1)
    expect(computePageCountFromScrollWidth(682, 680, 48, 1)).toBe(1)
    expect(computePageCountFromScrollWidth(1408, 680, 48, 1)).toBe(2)
    expect(computePageCountFromScrollWidth(2136, 680, 48, 1)).toBe(3)
    // Even if browser includes trailing gap (3 * 728 = 2184)
    expect(computePageCountFromScrollWidth(2184, 680, 48, 1)).toBe(3)

    // Spread: C=560, G=72, step=632
    // Single column of content inside 2-column viewport uses sentinel to report 1 page
    expect(computePageCountFromScrollWidth(1192, 560, 72, 2, 420)).toBe(1)
    // Two columns of content
    expect(computePageCountFromScrollWidth(1192, 560, 72, 2, 1100)).toBe(2)
    // Three columns of content (odd)
    expect(computePageCountFromScrollWidth(1824, 560, 72, 2, 1700)).toBe(3)
  })

  it("snaps spread page indices to even boundaries and formats indicators accurately", () => {
    expect(snapPageToSpread(0, 12, 2)).toBe(0)
    expect(snapPageToSpread(1, 12, 2)).toBe(0)
    expect(snapPageToSpread(3, 12, 2)).toBe(2)
    expect(snapPageToSpread(15, 5, 2)).toBe(4)

    expect(formatPageIndicator(2, 12, 1)).toEqual({
      startPage: 3,
      endPage: 3,
      totalPages: 12,
      percent: 25,
      label: "第 3 / 12 页 · 25%",
    })
    expect(formatPageIndicator(2, 12, 2)).toEqual({
      startPage: 3,
      endPage: 4,
      totalPages: 12,
      percent: 33,
      label: "第 3–4 / 12 页 · 33%",
    })
    expect(formatPageIndicator(4, 5, 2)).toEqual({
      startPage: 5,
      endPage: 5,
      totalPages: 5,
      percent: 100,
      label: "第 5 / 5 页 · 100%",
    })
  })
})
