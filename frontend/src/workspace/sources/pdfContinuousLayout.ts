export const PDF_PAGE_GAP_PX = 12
export const PDF_STAGE_PADDING_PX = 16
export const DEFAULT_PDF_PAGE_SIZE = { width: 595, height: 842 } as const
export const FIT_WIDTH_MIN_SCALE = 0.25
export const FIT_WIDTH_MAX_SCALE = 3

export interface PdfPageDimension {
  width: number
  height: number
}

export interface PdfPageLayout {
  page: number
  top: number
  bottom: number
  width: number
  height: number
}

export function buildContinuousPageLayouts(
  numPages: number,
  pageDimensions: ReadonlyMap<number, PdfPageDimension>,
  defaultSize: PdfPageDimension,
  scale: number,
  gapPx: number = PDF_PAGE_GAP_PX,
): PdfPageLayout[] {
  if (!Number.isSafeInteger(numPages) || numPages <= 0) return []
  const safeScale = Number.isFinite(scale) && scale > 0 ? scale : 1
  const fallbackWidth =
    Number.isFinite(defaultSize.width) && defaultSize.width > 0
      ? defaultSize.width
      : DEFAULT_PDF_PAGE_SIZE.width
  const fallbackHeight =
    Number.isFinite(defaultSize.height) && defaultSize.height > 0
      ? defaultSize.height
      : DEFAULT_PDF_PAGE_SIZE.height

  const layouts: PdfPageLayout[] = new Array(numPages)
  let top = 0
  for (let i = 0; i < numPages; i += 1) {
    const page = i + 1
    const dim = pageDimensions.get(page)
    const baseW =
      dim && Number.isFinite(dim.width) && dim.width > 0
        ? dim.width
        : fallbackWidth
    const baseH =
      dim && Number.isFinite(dim.height) && dim.height > 0
        ? dim.height
        : fallbackHeight
    const width = Math.max(1, Math.floor(baseW * safeScale))
    const height = Math.max(1, Math.floor(baseH * safeScale))
    const bottom = top + height
    layouts[i] = { page, top, bottom, width, height }
    top = bottom + gapPx
  }
  return layouts
}

export function getPageTargetScrollTop(
  layouts: readonly PdfPageLayout[],
  targetPage: number,
  paddingTop: number = PDF_STAGE_PADDING_PX,
): number {
  if (layouts.length === 0) return 0
  const idx = Math.min(layouts.length - 1, Math.max(0, Math.floor(targetPage) - 1))
  if (idx === 0) return 0
  return Math.max(0, paddingTop + layouts[idx].top)
}

export function computeVisiblePage(
  layouts: readonly PdfPageLayout[],
  scrollTop: number,
  viewportHeight: number,
  paddingTop: number = PDF_STAGE_PADDING_PX,
): number {
  if (layouts.length === 0) return 1
  if (layouts.length === 1) return 1

  const safeScrollTop = Number.isFinite(scrollTop) ? Math.max(0, scrollTop) : 0
  const safeViewportHeight =
    Number.isFinite(viewportHeight) && viewportHeight > 0 ? viewportHeight : 600

  if (safeScrollTop <= 2) {
    return 1
  }

  const totalContentHeight = paddingTop * 2 + layouts[layouts.length - 1].bottom
  const maxScrollTop = Math.max(0, totalContentHeight - safeViewportHeight)
  if (maxScrollTop > 0 && safeScrollTop >= maxScrollTop - 2) {
    return layouts[layouts.length - 1].page
  }

  const viewTop = safeScrollTop - paddingTop
  const viewBottom = viewTop + safeViewportHeight
  const viewCenter = (viewTop + viewBottom) / 2

  let bestPage = layouts[0].page
  let bestOverlap = -1
  let bestCenterDist = Number.POSITIVE_INFINITY

  for (let i = 0; i < layouts.length; i += 1) {
    const layout = layouts[i]
    const overlap =
      Math.min(layout.bottom, viewBottom) - Math.max(layout.top, viewTop)
    if (overlap <= 0) {
      if (bestOverlap <= 0) {
        const pageCenter = (layout.top + layout.bottom) / 2
        const dist = Math.abs(pageCenter - viewCenter)
        if (dist < bestCenterDist) {
          bestCenterDist = dist
          bestPage = layout.page
        }
      }
      continue
    }
    const pageCenter = (layout.top + layout.bottom) / 2
    const dist = Math.abs(pageCenter - viewCenter)
    if (
      overlap > bestOverlap + 1 ||
      (Math.abs(overlap - bestOverlap) <= 1 && dist < bestCenterDist)
    ) {
      bestOverlap = overlap
      bestCenterDist = dist
      bestPage = layout.page
    }
  }

  return bestPage
}

/**
 * Returns page numbers to keep mounted and rendered near the viewport,
 * ordered by rendering priority (activePage first, then nearest neighbors).
 */
export function computeRenderWindow(
  layouts: readonly PdfPageLayout[],
  scrollTop: number,
  viewportHeight: number,
  activePage: number,
  paddingTop: number = PDF_STAGE_PADDING_PX,
  maxPages: number = 7,
): number[] {
  if (layouts.length === 0) return []
  const clampedActive = Math.min(
    layouts.length,
    Math.max(1, Math.floor(activePage)),
  )
  const safeScrollTop = Number.isFinite(scrollTop) ? Math.max(0, scrollTop) : 0
  const safeViewportHeight =
    Number.isFinite(viewportHeight) && viewportHeight > 0 ? viewportHeight : 600

  const viewTop = safeScrollTop - paddingTop
  const viewBottom = viewTop + safeViewportHeight
  const overscan = Math.min(900, Math.max(360, safeViewportHeight * 0.75))
  const windowTop = viewTop - overscan
  const windowBottom = viewBottom + overscan

  const candidates = new Set<number>()
  let firstVisible = -1
  let lastVisible = -1

  for (let i = 0; i < layouts.length; i += 1) {
    const layout = layouts[i]
    if (layout.bottom >= viewTop && layout.top <= viewBottom) {
      if (firstVisible === -1) firstVisible = layout.page
      lastVisible = layout.page
    }
    if (layout.bottom >= windowTop && layout.top <= windowBottom) {
      candidates.add(layout.page)
    }
  }

  candidates.add(clampedActive)
  if (clampedActive > 1) candidates.add(clampedActive - 1)
  if (clampedActive < layouts.length) candidates.add(clampedActive + 1)

  if (firstVisible !== -1) {
    if (firstVisible > 1) candidates.add(firstVisible - 1)
    if (lastVisible < layouts.length) candidates.add(lastVisible + 1)
  }

  const ordered = Array.from(candidates).sort((a, b) => {
    const distA = Math.abs(a - clampedActive)
    const distB = Math.abs(b - clampedActive)
    if (distA !== distB) return distA - distB
    // Prefer forward page (next page) ahead of backward page at equal distance
    if (a > clampedActive && b < clampedActive) return -1
    if (b > clampedActive && a < clampedActive) return 1
    return a - b
  })

  return ordered.slice(0, Math.max(1, maxPages))
}

export function computeZoomAnchoredScrollTop(
  prevLayouts: readonly PdfPageLayout[],
  nextLayouts: readonly PdfPageLayout[],
  prevScrollTop: number,
  anchorPage: number,
  paddingTop: number = PDF_STAGE_PADDING_PX,
): number {
  if (
    prevLayouts.length === 0 ||
    nextLayouts.length === 0 ||
    prevLayouts.length !== nextLayouts.length
  ) {
    return 0
  }
  const idx = Math.min(
    prevLayouts.length - 1,
    Math.max(0, Math.floor(anchorPage) - 1),
  )
  const prevPage = prevLayouts[idx]
  const nextPage = nextLayouts[idx]
  const prevTop = idx === 0 ? 0 : paddingTop + prevPage.top
  const nextTop = idx === 0 ? 0 : paddingTop + nextPage.top

  const safePrevScroll = Number.isFinite(prevScrollTop)
    ? Math.max(0, prevScrollTop)
    : 0
  const offsetPx = safePrevScroll - prevTop
  const ratio = prevPage.height > 0 ? offsetPx / prevPage.height : 0
  const clampedRatio = Math.max(-0.5, Math.min(1.5, ratio))
  return Math.max(0, Math.round(nextTop + clampedRatio * nextPage.height))
}

export function computeFitWidthScale(
  stageClientWidth: number,
  referencePageWidth: number,
  horizontalPaddingPx: number = PDF_STAGE_PADDING_PX * 2,
): number {
  if (
    !Number.isFinite(stageClientWidth) ||
    stageClientWidth <= 0 ||
    !Number.isFinite(referencePageWidth) ||
    referencePageWidth <= 0
  ) {
    return 1
  }
  const availableWidth = Math.max(80, stageClientWidth - horizontalPaddingPx)
  const raw = availableWidth / referencePageWidth
  const clamped = Math.min(
    FIT_WIDTH_MAX_SCALE,
    Math.max(FIT_WIDTH_MIN_SCALE, raw),
  )
  return Math.round(clamped * 1000) / 1000
}
