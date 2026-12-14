import { describe, expect, test } from "vitest"
import {
  buildContinuousPageLayouts,
  computeFitWidthScale,
  computeRenderWindow,
  computeVisiblePage,
  computeZoomAnchoredScrollTop,
  getPageTargetScrollTop,
  PDF_PAGE_GAP_PX,
} from "./pdfContinuousLayout"

describe("pdfContinuousLayout continuous page geometry and viewport tracking", () => {
  test("computes cumulative page layouts with mixed page dimensions and scale", () => {
    const dims = new Map<number, { width: number; height: number }>([
      [1, { width: 600, height: 800 }],
      [2, { width: 800, height: 600 }],
    ])
    const layouts = buildContinuousPageLayouts(
      3,
      dims,
      { width: 600, height: 800 },
      1.5,
      PDF_PAGE_GAP_PX,
    )

    expect(layouts).toHaveLength(3)
    expect(layouts[0]).toEqual({
      page: 1,
      top: 0,
      bottom: 1200,
      width: 900,
      height: 1200,
    })
    expect(layouts[1]).toEqual({
      page: 2,
      top: 1200 + PDF_PAGE_GAP_PX,
      bottom: 1200 + PDF_PAGE_GAP_PX + 900,
      width: 1200,
      height: 900,
    })
    expect(layouts[2]).toEqual({
      page: 3,
      top: 1200 + PDF_PAGE_GAP_PX + 900 + PDF_PAGE_GAP_PX,
      bottom: 1200 + PDF_PAGE_GAP_PX + 900 + PDF_PAGE_GAP_PX + 1200,
      width: 900,
      height: 1200,
    })
  })

  test("tracks visible page accurately across continuous vertical scrolling", () => {
    const layouts = buildContinuousPageLayouts(
      5,
      new Map(),
      { width: 600, height: 800 },
      1,
      12,
    )
    const paddingTop = 16
    const viewportHeight = 700

    // Top of document -> page 1
    expect(computeVisiblePage(layouts, 0, viewportHeight, paddingTop)).toBe(1)

    // Still mostly on page 1 (page 1 visible 416px, page 2 visible 272px)
    expect(computeVisiblePage(layouts, 400, viewportHeight, paddingTop)).toBe(1)

    // Crossed boundary: page 2 now dominates viewport
    expect(computeVisiblePage(layouts, 520, viewportHeight, paddingTop)).toBe(2)

    // Scrolled to page 4
    const page4Scroll = getPageTargetScrollTop(layouts, 4, paddingTop)
    expect(
      computeVisiblePage(layouts, page4Scroll, viewportHeight, paddingTop),
    ).toBe(4)

    // Scrolled all the way to bottom -> last page (5)
    const totalScrollHeight =
      paddingTop * 2 + layouts[layouts.length - 1].bottom
    const maxScrollTop = totalScrollHeight - viewportHeight
    expect(
      computeVisiblePage(layouts, maxScrollTop, viewportHeight, paddingTop),
    ).toBe(5)
  })

  test("restricts render window strictly to pages near viewport and active page", () => {
    const layouts = buildContinuousPageLayouts(
      20,
      new Map(),
      { width: 600, height: 800 },
      1,
      12,
    )
    const paddingTop = 16
    const viewportHeight = 700

    // At page 1, only pages 1..2 (or at most 3) are near viewport; distant pages are excluded
    const topWindow = computeRenderWindow(layouts, 0, viewportHeight, 1, paddingTop)
    expect(topWindow[0]).toBe(1)
    expect(topWindow).toContain(2)
    expect(topWindow.length).toBeLessThanOrEqual(4)
    expect(topWindow).not.toContain(10)
    expect(topWindow).not.toContain(20)

    // Jumping to page 12 shifts render window around page 12, prioritizing 12 first
    const page12Scroll = getPageTargetScrollTop(layouts, 12, paddingTop)
    const midWindow = computeRenderWindow(
      layouts,
      page12Scroll,
      viewportHeight,
      12,
      paddingTop,
    )
    expect(midWindow[0]).toBe(12)
    expect(midWindow).toContain(11)
    expect(midWindow).toContain(13)
    expect(midWindow).not.toContain(1)
    expect(midWindow).not.toContain(20)
  })

  test("preserves scroll anchor page and relative offset across zoom changes", () => {
    const prevLayouts = buildContinuousPageLayouts(
      5,
      new Map(),
      { width: 600, height: 800 },
      1,
      12,
    )
    const nextLayouts = buildContinuousPageLayouts(
      5,
      new Map(),
      { width: 600, height: 800 },
      1.5,
      12,
    )
    const paddingTop = 16

    // User is 25% down page 3 at scale 1.0
    const prevScrollTop = paddingTop + prevLayouts[2].top + 200
    const nextScrollTop = computeZoomAnchoredScrollTop(
      prevLayouts,
      nextLayouts,
      prevScrollTop,
      3,
      paddingTop,
    )
    // At scale 1.5, page 3 height is 1200 -> 25% down page 3 is +300
    expect(nextScrollTop).toBeCloseTo(paddingTop + nextLayouts[2].top + 300, 0)
  })

  test("computes bounded fit-width scale from stage width and reference page width", () => {
    expect(computeFitWidthScale(932, 600, 32)).toBeCloseTo(1.5, 3)
    expect(computeFitWidthScale(332, 600, 32)).toBeCloseTo(0.5, 3)
    // Clamps extreme narrow/wide viewports
    expect(computeFitWidthScale(80, 600, 32)).toBeGreaterThanOrEqual(0.25)
    expect(computeFitWidthScale(4000, 600, 32)).toBeLessThanOrEqual(3)
    // Safe fallback on invalid dimensions
    expect(computeFitWidthScale(0, 600, 32)).toBe(1)
    expect(computeFitWidthScale(800, 0, 32)).toBe(1)
  })
})
