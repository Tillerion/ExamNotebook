import { storage as scopedStorage } from "../../cloud/client"
export type BookReadingLayout = "single" | "spread" | "scroll"
export type EffectiveBookLayout = "single" | "spread" | "scroll"
export type BookTurnEffect = "cover" | "flip3d" | "slide" | "fade" | "none"
export type BookTurnSpeed = "fast" | "standard" | "slow"

export interface BookReaderPreferences {
  layout: BookReadingLayout
  effect: BookTurnEffect
  speed: BookTurnSpeed
}

export interface BookChapterPageProgress {
  pageIndex: number
  ratio: number
  updatedAt: number
}

export interface BookPageMetrics {
  effectiveLayout: "single" | "spread"
  pagesPerView: 1 | 2
  sheetWidth: number
  sheetHeight: number
  padX: number
  padTop: number
  padBottom: number
  viewportWidth: number
  viewportHeight: number
  columnWidth: number
  columnGap: number
  /** Horizontal distance between adjacent single columns (columnWidth + columnGap) */
  colStep: number
  /** Horizontal distance moved on one page/spread turn (colStep * pagesPerView) */
  turnStep: number
}

export const BOOK_SPREAD_MIN_WIDTH = 980

export const BOOK_TURN_SPEED_MS: Record<BookTurnSpeed, number> = {
  fast: 160,
  standard: 260,
  slow: 380,
}

export const BOOK_LAYOUT_OPTIONS: Array<{
  value: BookReadingLayout
  label: string
  shortLabel: string
  hint: string
}> = [
  { value: "single", label: "单页翻阅", shortLabel: "单页", hint: "居中纸页，一屏一页" },
  { value: "spread", label: "双页对开", shortLabel: "双页", hint: "宽屏精装左右摊开" },
  { value: "scroll", label: "上下滚动", shortLabel: "滚动", hint: "连续纸页自由滚动" },
]

export const BOOK_TURN_EFFECT_OPTIONS: Array<{
  value: BookTurnEffect
  label: string
  hint: string
}> = [
  { value: "cover", label: "左右覆盖", hint: "底页稳住，新页带纸边微阴影滑覆" },
  { value: "flip3d", label: "纸张 3D", hint: "实体折页透视与书脊光影翻转" },
  { value: "slide", label: "水平切换", hint: "GPU 合成平滑推拉换页" },
  { value: "fade", label: "渐隐", hint: "极简护眼淡入淡出过渡" },
  { value: "none", label: "无动画", hint: "零延迟直切" },
]

export const BOOK_TURN_SPEED_OPTIONS: Array<{
  value: BookTurnSpeed
  label: string
  ms: number
}> = [
  { value: "fast", label: "快", ms: 160 },
  { value: "standard", label: "标准", ms: 260 },
  { value: "slow", label: "舒缓", ms: 380 },
]

export const DEFAULT_BOOK_READER_PREFS: BookReaderPreferences = {
  layout: "single",
  effect: "cover",
  speed: "standard",
}

const PREFS_STORAGE_KEY = "examnotebook.studyBook.readerPrefs.v1"
const PROGRESS_STORAGE_KEY = "examnotebook.studyBook.pageProgress.v1"
const MAX_PROGRESS_ENTRIES = 120

function isValidLayout(v: unknown): v is BookReadingLayout {
  return v === "single" || v === "spread" || v === "scroll"
}

function isValidEffect(v: unknown): v is BookTurnEffect {
  return v === "cover" || v === "flip3d" || v === "slide" || v === "fade" || v === "none"
}

function isValidSpeed(v: unknown): v is BookTurnSpeed {
  return v === "fast" || v === "standard" || v === "slow"
}

export function loadBookReaderPrefs(): BookReaderPreferences {
  if (typeof window === "undefined") return { ...DEFAULT_BOOK_READER_PREFS }
  try {
    const raw = scopedStorage("localStorage").getItem(PREFS_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_BOOK_READER_PREFS }
    const parsed = JSON.parse(raw) as Partial<BookReaderPreferences> | null
    if (!parsed || typeof parsed !== "object") return { ...DEFAULT_BOOK_READER_PREFS }
    return {
      layout: isValidLayout(parsed.layout) ? parsed.layout : DEFAULT_BOOK_READER_PREFS.layout,
      effect: isValidEffect(parsed.effect) ? parsed.effect : DEFAULT_BOOK_READER_PREFS.effect,
      speed: isValidSpeed(parsed.speed) ? parsed.speed : DEFAULT_BOOK_READER_PREFS.speed,
    }
  } catch {
    return { ...DEFAULT_BOOK_READER_PREFS }
  }
}

export function saveBookReaderPrefs(prefs: BookReaderPreferences): void {
  if (typeof window === "undefined") return
  try {
    scopedStorage("localStorage").setItem(PREFS_STORAGE_KEY, JSON.stringify(prefs))
  } catch {
    // ignore storage quota errors
  }
}

export function loadBookChapterPageProgress(
  bookId: string,
  chapterId: string,
): BookChapterPageProgress | null {
  if (typeof window === "undefined" || !bookId || !chapterId) return null
  try {
    const raw = scopedStorage("localStorage").getItem(PROGRESS_STORAGE_KEY)
    if (!raw) return null
    const map = JSON.parse(raw) as Record<string, BookChapterPageProgress> | null
    if (!map || typeof map !== "object") return null
    const entry = map[`${bookId}:${chapterId}`]
    if (!entry || typeof entry.pageIndex !== "number" || typeof entry.ratio !== "number") {
      return null
    }
    return {
      pageIndex: Math.max(0, Math.floor(entry.pageIndex)),
      ratio: Math.min(1, Math.max(0, entry.ratio)),
      updatedAt: typeof entry.updatedAt === "number" ? entry.updatedAt : Date.now(),
    }
  } catch {
    return null
  }
}

export function saveBookChapterPageProgress(
  bookId: string,
  chapterId: string,
  pageIndex: number,
  totalPages: number,
): void {
  if (typeof window === "undefined" || !bookId || !chapterId) return
  try {
    const raw = scopedStorage("localStorage").getItem(PROGRESS_STORAGE_KEY)
    const parsed = raw ? (JSON.parse(raw) as Record<string, BookChapterPageProgress>) : {}
    const map: Record<string, BookChapterPageProgress> =
      parsed && typeof parsed === "object" ? { ...parsed } : {}
    const maxIdx = Math.max(1, totalPages - 1)
    const clampedIdx = Math.max(0, Math.min(Math.max(0, totalPages - 1), Math.floor(pageIndex)))
    map[`${bookId}:${chapterId}`] = {
      pageIndex: clampedIdx,
      ratio: totalPages <= 1 ? 0 : Math.min(1, Math.max(0, clampedIdx / maxIdx)),
      updatedAt: Date.now(),
    }
    const keys = Object.keys(map)
    if (keys.length > MAX_PROGRESS_ENTRIES) {
      keys
        .sort((a, b) => (map[a]?.updatedAt ?? 0) - (map[b]?.updatedAt ?? 0))
        .slice(0, keys.length - MAX_PROGRESS_ENTRIES)
        .forEach((k) => {
          delete map[k]
        })
    }
    scopedStorage("localStorage").setItem(PROGRESS_STORAGE_KEY, JSON.stringify(map))
  } catch {
    // ignore storage quota errors
  }
}

export function resolveEffectiveBookLayout(
  preferredLayout: BookReadingLayout,
  stageWidth: number,
): EffectiveBookLayout {
  if (preferredLayout === "scroll") return "scroll"
  if (preferredLayout === "spread") {
    return stageWidth >= BOOK_SPREAD_MIN_WIDTH ? "spread" : "single"
  }
  return "single"
}

export function computeBookPageMetrics(
  effectiveLayout: "single" | "spread",
  stageWidth: number,
  stageHeight: number,
): BookPageMetrics {
  const safeW = Math.max(320, Math.floor(stageWidth || 860))
  const safeH = Math.max(360, Math.floor(stageHeight || 680))
  const footerBarHeight = 38
  const outerVertPadding = safeH >= 640 ? 22 : 12
  const sheetHeight = Math.max(300, safeH - outerVertPadding - footerBarHeight)

  if (effectiveLayout === "spread") {
    const sideMargin = safeW >= 1440 ? 40 : 24
    const targetSheetW = Math.min(1380, Math.max(760, safeW - sideMargin * 2))
    const padX = targetSheetW >= 1140 ? 46 : 34
    const padTop = 26
    const padBottom = 22
    const spineGap = targetSheetW >= 1140 ? 72 : 52
    const rawViewportW = Math.max(480, targetSheetW - padX * 2)
    const columnWidth = Math.max(200, Math.floor((rawViewportW - spineGap) / 2))
    const viewportWidth = columnWidth * 2 + spineGap
    const sheetWidth = viewportWidth + padX * 2
    const viewportHeight = Math.max(220, sheetHeight - padTop - padBottom)
    const colStep = columnWidth + spineGap
    return {
      effectiveLayout: "spread",
      pagesPerView: 2,
      sheetWidth,
      sheetHeight,
      padX,
      padTop,
      padBottom,
      viewportWidth,
      viewportHeight,
      columnWidth,
      columnGap: spineGap,
      colStep,
      turnStep: colStep * 2,
    }
  }

  const sideMargin = safeW >= 900 ? 32 : safeW >= 680 ? 18 : 8
  const targetSheetW = Math.min(780, Math.max(280, safeW - sideMargin * 2))
  const padX = targetSheetW >= 620 ? 48 : targetSheetW >= 460 ? 28 : 16
  const padTop = targetSheetW >= 620 ? 28 : 20
  const padBottom = targetSheetW >= 620 ? 22 : 16
  const viewportWidth = Math.max(220, targetSheetW - padX * 2)
  const sheetWidth = viewportWidth + padX * 2
  const viewportHeight = Math.max(220, sheetHeight - padTop - padBottom)
  const columnWidth = viewportWidth
  const columnGap = 48
  const colStep = columnWidth + columnGap

  return {
    effectiveLayout: "single",
    pagesPerView: 1,
    sheetWidth,
    sheetHeight,
    padX,
    padTop,
    padBottom,
    viewportWidth,
    viewportHeight,
    columnWidth,
    columnGap,
    colStep,
    turnStep: colStep,
  }
}

export function computePageCountFromScrollWidth(
  scrollWidth: number,
  columnWidth: number,
  columnGap: number,
  pagesPerView: 1 | 2,
  sentinelRightRelative?: number,
): number {
  const colStep = columnWidth + columnGap
  if (colStep <= 0 || !Number.isFinite(scrollWidth) || scrollWidth <= 0) return 1
  const rawPages = Math.max(1, Math.ceil((scrollWidth - 4) / colStep))
  if (
    pagesPerView === 2 &&
    rawPages <= 2 &&
    typeof sentinelRightRelative === "number" &&
    Number.isFinite(sentinelRightRelative) &&
    sentinelRightRelative <= columnWidth + 6
  ) {
    return 1
  }
  return rawPages
}

export function snapPageToSpread(
  pageIndex: number,
  totalPages: number,
  pagesPerView: 1 | 2,
): number {
  const maxPage = Math.max(0, totalPages - 1)
  const clamped = Math.max(0, Math.min(maxPage, Math.floor(pageIndex)))
  if (pagesPerView === 2) {
    return clamped - (clamped % 2)
  }
  return clamped
}

export function formatPageIndicator(
  currentPageIndex: number,
  totalPages: number,
  pagesPerView: 1 | 2,
): {
  startPage: number
  endPage: number
  totalPages: number
  percent: number
  label: string
} {
  const safeTotal = Math.max(1, Math.floor(totalPages))
  const startPage = Math.min(safeTotal, Math.max(1, Math.floor(currentPageIndex) + 1))
  const endPage =
    pagesPerView === 2 ? Math.min(safeTotal, startPage + 1) : startPage
  const percent = Math.min(100, Math.max(0, Math.round((endPage / safeTotal) * 100)))
  const pageSpan = endPage > startPage ? `${startPage}–${endPage}` : `${startPage}`
  return {
    startPage,
    endPage,
    totalPages: safeTotal,
    percent,
    label: `第 ${pageSpan} / ${safeTotal} 页 · ${percent}%`,
  }
}

export function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches
  } catch {
    return false
  }
}
