import {actions,validKey,type Keys} from "./Shortcuts"
import { storage as scopedStorage } from "../cloud/client"
import { cleanModels } from "./modelPreferences"
import { normalizeHexColor } from "./accentColor"
import {
  FONT_DEFAULTS,
  isReadingLatinFont,
  isReadingWeight,
  isReadingZhFont,
  isUiLatinFont,
  isUiZhFont,
  type ReadingLatinFontId,
  type ReadingWeight,
  type ReadingZhFontId,
  type UiLatinFontId,
  type UiZhFontId,
} from "./fonts/fontCatalog"
export type { ReadingWeight } from "./fonts/fontCatalog"

export type ThemeMode = "light" | "dark" | "system"
export type DeviceProfile = "desktop" | "tablet" | "mobile"
export const DEVICE_PROFILE_LABELS: Record<DeviceProfile, string> = {
  desktop: "电脑端",
  tablet: "平板端",
  mobile: "手机端",
}
export type AccentColor = "green" | "blue" | "purple" | keyof typeof EXTRA_ACCENTS | "custom"
export const EXTRA_ACCENTS = {
  sea: { label: "深海蓝", swatch: "#315f91" },
  iris: { label: "雾紫", swatch: "#705a91" },
  chestnut: { label: "栗棕", swatch: "#876044" },
  wine: { label: "酒红", swatch: "#934451" },
  graphite: { label: "石墨灰", swatch: "#444a50" },
} as const
export const READING_PAPERS = {
  white: ["纯白", "#ffffff", "#1f1f1f"],
  warm: ["暖白", "#fffbf2", "#262521"],
  parchment: ["羊皮纸", "#f6edd8", "#2f2920"],
  sage: ["灰绿", "#ebf3ed", "#1e2624"],
} as const
export type ReadingPaper = keyof typeof READING_PAPERS
export const MIN_READING_SIZE = 10
export const MAX_READING_SIZE = 36
export const READING_SIZE_STEP = 0.5
export const READING_SIZE_LARGE_STEP = 2
export const READING_SIZE_FINE_STEP = 0.1
export const READING_SIZE_DECIMALS = 1

export const MIN_READING_SPACING = 1.1
export const MAX_READING_SPACING = 3.0
export const READING_SPACING_STEP = 0.05
export const READING_SPACING_LARGE_STEP = 0.1
export const READING_SPACING_FINE_STEP = 0.01
export const READING_SPACING_DECIMALS = 2

export const DEFAULT_PDF_FLOW_SIZE = 19

export const STUDY_DEFAULTS = {
  readingPaper: "white" as ReadingPaper,
  readingSize: 17.5,
  readingSpacing: 1.8,
  instantGrade: true,
  ...FONT_DEFAULTS,
}

export function clampReadingSize(value: number): number {
  if (!Number.isFinite(value)) return STUDY_DEFAULTS.readingSize
  const clamped = Math.min(MAX_READING_SIZE, Math.max(MIN_READING_SIZE, value))
  return Number(clamped.toFixed(READING_SIZE_DECIMALS))
}

export function clampPdfFlowSize(value: number, fallback = DEFAULT_PDF_FLOW_SIZE): number {
  if (!Number.isFinite(value)) return fallback
  const clamped = Math.min(MAX_READING_SIZE, Math.max(MIN_READING_SIZE, value))
  return Number(clamped.toFixed(READING_SIZE_DECIMALS))
}

export function clampReadingSpacing(value: number): number {
  if (!Number.isFinite(value)) return STUDY_DEFAULTS.readingSpacing
  const clamped = Math.min(MAX_READING_SPACING, Math.max(MIN_READING_SPACING, value))
  return Number(clamped.toFixed(READING_SPACING_DECIMALS))
}
export type UiScale = number
export type ReadingWidth = "standard" | "wide" | "full"

export const READING_WIDTH_OPTIONS: readonly {
  id: ReadingWidth
  label: string
  hint: string
}[] = [
  { id: "standard", label: "标准阅读", hint: "860px · 专注阅读" },
  { id: "wide", label: "舒展宽栏", hint: "1160px · 2K 宽屏" },
  { id: "full", label: "跟随画布", hint: "满宽 · 随边栏伸缩" },
]

export const DEFAULT_READING_WIDTH: ReadingWidth = "standard"

export function getReadingWidthCssVars(width: ReadingWidth): Record<string, string> {
  if (width === "full") {
    return {
      "--sn-reading-max-width": "100%",
      "--sn-chat-max-width": "100%",
      "--sn-quiz-max-width": "100%",
      "--sn-md-max-width": "100%",
    }
  }
  if (width === "wide") {
    return {
      "--sn-reading-max-width": "1160px",
      "--sn-chat-max-width": "1080px",
      "--sn-quiz-max-width": "1120px",
      "--sn-md-max-width": "1120px",
    }
  }
  return {
    "--sn-reading-max-width": "860px",
    "--sn-chat-max-width": "780px",
    "--sn-quiz-max-width": "820px",
    "--sn-md-max-width": "min(76ch, 820px)",
  }
}

export const MIN_UI_SCALE = 0.5
export const MAX_UI_SCALE = 2
export const MIN_UI_SCALE_PERCENT = 50
export const MAX_UI_SCALE_PERCENT = 200

export interface WorkspacePreferences {
  composerModel?: import("./settings/learningPersonalizationApi").GlobalComposerLocalPref
  forgeModel?: { key: string; reasoning_effort?: string; fast_reasoning_effort?: string }
  readingPaper: ReadingPaper
  readingSize: number
  readingSpacing: number
  pdfFlowSize: number
  readingZhFont: ReadingZhFontId
  readingLatinFont: ReadingLatinFontId
  readingWeight?: ReadingWeight
  uiZhFont: UiZhFontId
  uiLatinFont: UiLatinFontId
  instantGrade: boolean
  leftWidth: number
  rightWidth: number
  leftCollapsed: boolean
  rightCollapsed: boolean
  themeMode: ThemeMode
  accentColor: AccentColor
  customAccentHex: string
  uiScale: UiScale
  shortcuts: Keys
  readingWidth: ReadingWidth
  courseArt: boolean
  forgeTools: string[]
  forgeNewTab: boolean
}

export const PREFERENCES_STORAGE_KEY = "examnotebook.workspace.prefs.v1"

export const DEFAULT_CUSTOM_ACCENT_HEX = "#2643e6"
export const DEFAULT_UI_SCALE: UiScale = 1

export const DEFAULT_LEFT_WIDTH = 271
export const DEFAULT_RIGHT_WIDTH = 317
export const MIN_LEFT_WIDTH = 200
export const MAX_LEFT_WIDTH = 420
export const MIN_RIGHT_WIDTH = 220
export const MAX_RIGHT_WIDTH = 440
export const RESIZER_STEP_PX = 16
export const RESIZER_LARGE_STEP_PX = 48

export const DEFAULT_PREFERENCES: WorkspacePreferences = {
  leftWidth: DEFAULT_LEFT_WIDTH,
  rightWidth: DEFAULT_RIGHT_WIDTH,
  leftCollapsed: false,
  rightCollapsed: false,
  themeMode: "light",
  accentColor: "green",
  shortcuts: {},
  ...STUDY_DEFAULTS,
  pdfFlowSize: DEFAULT_PDF_FLOW_SIZE,
  customAccentHex: DEFAULT_CUSTOM_ACCENT_HEX,
  uiScale: DEFAULT_UI_SCALE,
  readingWidth: DEFAULT_READING_WIDTH,
  courseArt: true,
  forgeTools: ["study-book", "exam-paper", "flashcards", "quiz"],
  forgeNewTab: true,
}

export const DEVICE_APPEARANCE_KEYS = [
  "themeMode",
  "accentColor",
  "customAccentHex",
  "uiScale",
  "readingPaper",
  "readingSize",
  "readingSpacing",
  "readingWidth",
  "readingZhFont",
  "readingLatinFont",
  "readingWeight",
  "uiZhFont",
  "uiLatinFont",
  "courseArt",
  "pdfFlowSize",
] as const

export type DeviceAppearanceKey = typeof DEVICE_APPEARANCE_KEYS[number]
export type DeviceAppearance = Pick<WorkspacePreferences, DeviceAppearanceKey>

export const PROFILE_LAYOUT_DEFAULTS: Record<
  DeviceProfile,
  Pick<WorkspacePreferences, "readingSize" | "readingSpacing" | "uiScale" | "readingWidth" | "pdfFlowSize">
> = {
  desktop: {
    readingSize: 17.5,
    readingSpacing: 1.8,
    uiScale: 1,
    readingWidth: "standard",
    pdfFlowSize: 19,
  },
  tablet: {
    readingSize: 16.5,
    readingSpacing: 1.75,
    uiScale: 1,
    readingWidth: "standard",
    pdfFlowSize: 18,
  },
  mobile: {
    readingSize: 15.5,
    readingSpacing: 1.7,
    uiScale: 1,
    readingWidth: "standard",
    pdfFlowSize: 17,
  },
}

export function getProfileDefaults(profile: DeviceProfile): WorkspacePreferences {
  return {
    ...DEFAULT_PREFERENCES,
    ...PROFILE_LAYOUT_DEFAULTS[profile],
  }
}

export function getProfileAppearanceDefaults(profile: DeviceProfile): DeviceAppearance {
  const full = getProfileDefaults(profile)
  return Object.fromEntries(
    DEVICE_APPEARANCE_KEYS.map((key) => [key, full[key]]),
  ) as DeviceAppearance
}

export function pickDeviceAppearance(prefs: Partial<WorkspacePreferences>, fallbackProfile: DeviceProfile = "desktop"): DeviceAppearance {
  const clean = sanitizePreferences({ ...getProfileDefaults(fallbackProfile), ...prefs }, fallbackProfile)
  return Object.fromEntries(
    DEVICE_APPEARANCE_KEYS.map((key) => [key, clean[key]]),
  ) as DeviceAppearance
}

export function getPreferencesStorageKey(profile: DeviceProfile = "desktop"): string {
  return profile === "desktop" ? PREFERENCES_STORAGE_KEY : `${PREFERENCES_STORAGE_KEY}:${profile}`
}

/**
 * Stable device profile detection based strictly on window/screen width and pointer/shell hints.
 * Deliberately avoids innerHeight / visualViewport.height so virtual keyboard toggles never
 * jitter between mobile and tablet profiles.
 */
export function detectDeviceProfile(): DeviceProfile {
  if (typeof window === "undefined") return "desktop"
  if ("__examNotebookDesktop" in window) return "desktop"
  const ua = typeof navigator !== "undefined" ? navigator.userAgent || "" : ""
  const maxTouch = typeof navigator !== "undefined" ? navigator.maxTouchPoints || 0 : 0
  const coarse =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(pointer: coarse)").matches
      : false
  const isTouch = maxTouch > 0 && (coarse || /Android|iPhone|iPad/i.test(ua))
  const isPreview =
    (typeof location !== "undefined" &&
      new URLSearchParams(location.search).get("preview") === "fusion") ||
    "__examDevPreview" in window
  const width = window.innerWidth || (typeof screen !== "undefined" ? screen.width : 1280)
  const screenShort =
    typeof screen !== "undefined" && screen.width > 0 && screen.height > 0
      ? Math.min(screen.width, screen.height)
      : width
  if (isTouch || isPreview) {
    if (width < 640) return "mobile"
    if (isTouch && !isPreview && screenShort < 600 && /Mobile|iPhone/i.test(ua)) {
      return "mobile"
    }
    return "tablet"
  }
  if (width < 640) return "mobile"
  return "desktop"
}

function clampNumber(value: number, min: number, max: number): number {
  if (!Number.isFinite(value)) return min
  return Math.round(Math.min(max, Math.max(min, value)))
}

function isThemeMode(value: unknown): value is ThemeMode {
  return value === "light" || value === "dark" || value === "system"
}

function isReadingWidth(value: unknown): value is ReadingWidth {
  return value === "standard" || value === "wide" || value === "full"
}

function isAccentColor(value: unknown): value is AccentColor {
  return (
    value === "green" ||
    value === "blue" ||
    value === "purple" ||
    (typeof value === "string" && Object.hasOwn(EXTRA_ACCENTS, value)) ||
    value === "custom"
  )
}

export function clampUiScalePercent(percent: number): number {
  if (!Number.isFinite(percent)) return 100
  return Math.round(
    Math.min(MAX_UI_SCALE_PERCENT, Math.max(MIN_UI_SCALE_PERCENT, percent)),
  )
}

export function percentToUiScale(percent: number): UiScale {
  return clampUiScalePercent(percent) / 100
}

export function uiScaleToPercent(scale: UiScale): number {
  if (!Number.isFinite(scale)) return 100
  return clampUiScalePercent(Math.round(scale * 100))
}

export function normalizeUiScale(value: unknown): UiScale {
  if (
    typeof value !== "number" ||
    !Number.isFinite(value) ||
    value < MIN_UI_SCALE ||
    value > MAX_UI_SCALE
  ) {
    return DEFAULT_UI_SCALE
  }
  return Math.round(value * 100) / 100
}

export function sanitizePreferences(
  raw: unknown,
  profile: DeviceProfile = "desktop",
): WorkspacePreferences {
  const defaults = getProfileDefaults(profile)
  if (!raw || typeof raw !== "object") {
    return { ...defaults }
  }
  const obj = raw as Record<string, unknown>
  const normalizedHex = normalizeHexColor(obj.customAccentHex)
  const rawAccent = isAccentColor(obj.accentColor)
    ? obj.accentColor
    : defaults.accentColor
  // If custom accent was saved with a corrupted hex value, fall back safely to green
  const safeAccent =
    rawAccent === "custom" && !normalizedHex
      ? defaults.accentColor
      : rawAccent

  return {
    leftWidth:
      typeof obj.leftWidth === "number" && Number.isFinite(obj.leftWidth)
        ? clampNumber(obj.leftWidth, MIN_LEFT_WIDTH, MAX_LEFT_WIDTH)
        : DEFAULT_LEFT_WIDTH,
    rightWidth:
      typeof obj.rightWidth === "number" && Number.isFinite(obj.rightWidth)
        ? clampNumber(obj.rightWidth, MIN_RIGHT_WIDTH, MAX_RIGHT_WIDTH)
        : DEFAULT_RIGHT_WIDTH,
    leftCollapsed:
      typeof obj.leftCollapsed === "boolean"
        ? obj.leftCollapsed
        : defaults.leftCollapsed,
    rightCollapsed:
      typeof obj.rightCollapsed === "boolean"
        ? obj.rightCollapsed
        : defaults.rightCollapsed,
    themeMode: isThemeMode(obj.themeMode)
      ? obj.themeMode
      : defaults.themeMode,
    accentColor: safeAccent,
    ...cleanModels(obj),
    readingPaper: typeof obj.readingPaper === "string" && Object.hasOwn(READING_PAPERS, obj.readingPaper)
      ? obj.readingPaper as ReadingPaper : defaults.readingPaper,
    readingSize: typeof obj.readingSize === "number" && Number.isFinite(obj.readingSize) && obj.readingSize >= MIN_READING_SIZE && obj.readingSize <= MAX_READING_SIZE
      ? Number(obj.readingSize.toFixed(READING_SIZE_DECIMALS)) : defaults.readingSize,
    readingSpacing: typeof obj.readingSpacing === "number" && Number.isFinite(obj.readingSpacing) && obj.readingSpacing >= MIN_READING_SPACING && obj.readingSpacing <= MAX_READING_SPACING
      ? Number(obj.readingSpacing.toFixed(READING_SPACING_DECIMALS)) : defaults.readingSpacing,
    pdfFlowSize: typeof obj.pdfFlowSize === "number" && Number.isFinite(obj.pdfFlowSize) && obj.pdfFlowSize >= MIN_READING_SIZE && obj.pdfFlowSize <= MAX_READING_SIZE
      ? Number(obj.pdfFlowSize.toFixed(READING_SIZE_DECIMALS)) : defaults.pdfFlowSize,
    readingZhFont: isReadingZhFont(obj.readingZhFont) ? obj.readingZhFont : FONT_DEFAULTS.readingZhFont,
    readingLatinFont: isReadingLatinFont(obj.readingLatinFont) ? obj.readingLatinFont : FONT_DEFAULTS.readingLatinFont,
    ...(isReadingWeight(obj.readingWeight) ? { readingWeight: obj.readingWeight } : {}),
    uiZhFont: isUiZhFont(obj.uiZhFont) ? obj.uiZhFont : FONT_DEFAULTS.uiZhFont,
    uiLatinFont: isUiLatinFont(obj.uiLatinFont) ? obj.uiLatinFont : FONT_DEFAULTS.uiLatinFont,
    instantGrade: typeof obj.instantGrade === "boolean" ? obj.instantGrade : defaults.instantGrade,
    customAccentHex: normalizedHex ?? DEFAULT_CUSTOM_ACCENT_HEX,
    uiScale: normalizeUiScale(obj.uiScale),
    shortcuts: obj.shortcuts && typeof obj.shortcuts==="object" && Object.keys(obj.shortcuts).length
      ? Object.fromEntries(actions.flatMap(a=>{const k=(obj.shortcuts as Keys)[a];return k&&validKey(k)?[[a,k]]:[]}))
      : defaults.shortcuts,
    readingWidth: isReadingWidth(obj.readingWidth)
      ? obj.readingWidth
      : defaults.readingWidth,
    courseArt: obj.courseArt !== false,
    forgeTools: Array.isArray(obj.forgeTools) && obj.forgeTools.every(id => typeof id === "string" && /^[a-z0-9-]+$/.test(id))
      ? [...new Set(obj.forgeTools)] : defaults.forgeTools,
    forgeNewTab:
      obj.forgeNewTabV2 === true
        ? typeof obj.forgeNewTab === "boolean"
          ? obj.forgeNewTab
          : defaults.forgeNewTab
        : defaults.forgeNewTab,
  }
}

export function loadPreferences(
  storage?: Pick<Storage, "getItem"> | null,
  profile: DeviceProfile = "desktop",
): WorkspacePreferences {
  try {
    const store =
      storage !== undefined
        ? storage
        : typeof window !== "undefined"
          ? scopedStorage("localStorage")
          : null
    if (!store) return getProfileDefaults(profile)
    const raw = store.getItem(getPreferencesStorageKey(profile))
    if (!raw) return getProfileDefaults(profile)
    return sanitizePreferences(JSON.parse(raw), profile)
  } catch {
    return getProfileDefaults(profile)
  }
}

export function savePreferences(
  prefs: WorkspacePreferences,
  storage?: Pick<Storage, "setItem"> | null,
  desktopSync?: {
    scope: string; revision: number; pending: boolean
    basedOnReceipt?: boolean; submitted?: Partial<WorkspacePreferences>
  },
  profile: DeviceProfile = "desktop",
): boolean {
  try {
    const store =
      storage !== undefined
        ? storage
        : typeof window !== "undefined"
          ? scopedStorage("localStorage")
          : null
    if (!store) return false
    store.setItem(
      getPreferencesStorageKey(profile),
      JSON.stringify({
        ...sanitizePreferences({ ...prefs, forgeNewTabV2: true }, profile),
        forgeNewTabV2: true,
        desktopSync,
      }),
    )
    return true
  } catch {
    return false
  }
}

export function getCompactBreakpointPx(uiScale: UiScale = 1): number {
  const safeScale = normalizeUiScale(uiScale)
  return Math.max(768, Math.round(960 * safeScale))
}

export function getMinCenterWidth(
  containerWidth: number,
  uiScale: UiScale = 1,
): number {
  const safeScale = normalizeUiScale(uiScale)
  const effectiveWidth = containerWidth / safeScale
  const baseMin =
    effectiveWidth >= 1120 ? 380 : effectiveWidth >= 900 ? 340 : 280
  return Math.round(baseMin * safeScale)
}

export function getScaledPaneBounds(uiScale: UiScale = 1): {
  minLeft: number
  maxLeft: number
  defaultLeft: number
  minRight: number
  maxRight: number
  defaultRight: number
} {
  const safeScale = normalizeUiScale(uiScale)
  return {
    minLeft: Math.round(MIN_LEFT_WIDTH * safeScale),
    maxLeft: Math.round(MAX_LEFT_WIDTH * safeScale),
    defaultLeft: Math.round(DEFAULT_LEFT_WIDTH * safeScale),
    minRight: Math.round(MIN_RIGHT_WIDTH * safeScale),
    maxRight: Math.round(MAX_RIGHT_WIDTH * safeScale),
    defaultRight: Math.round(DEFAULT_RIGHT_WIDTH * safeScale),
  }
}

export function clampPaneWidths(params: {
  leftWidth: number
  rightWidth: number
  leftCollapsed: boolean
  rightCollapsed: boolean
  containerWidth: number
  uiScale?: UiScale
}): {
  leftWidth: number
  rightWidth: number
  maxLeft: number
  maxRight: number
  minLeft: number
  minRight: number
} {
  const { leftCollapsed, rightCollapsed, containerWidth } = params
  const uiScale = normalizeUiScale(params.uiScale ?? 1)
  const safeContainer =
    Number.isFinite(containerWidth) && containerWidth > 0 ? containerWidth : 1280
  const bounds = getScaledPaneBounds(uiScale)
  const minCenter = getMinCenterWidth(safeContainer, uiScale)

  const targetLeft = Math.round(params.leftWidth * uiScale)
  const targetRight = Math.round(params.rightWidth * uiScale)

  const activeRightForLeft = rightCollapsed
    ? 0
    : clampNumber(targetRight, bounds.minRight, bounds.maxRight)
  const rawMaxLeft = Math.min(
    bounds.maxLeft,
    Math.max(bounds.minLeft, safeContainer - minCenter - activeRightForLeft),
  )

  const clampedLeft = leftCollapsed
    ? clampNumber(targetLeft, bounds.minLeft, bounds.maxLeft)
    : clampNumber(targetLeft, bounds.minLeft, rawMaxLeft)

  const activeLeftForRight = leftCollapsed ? 0 : clampedLeft
  const rawMaxRight = Math.min(
    bounds.maxRight,
    Math.max(bounds.minRight, safeContainer - minCenter - activeLeftForRight),
  )

  const clampedRight = rightCollapsed
    ? clampNumber(targetRight, bounds.minRight, bounds.maxRight)
    : clampNumber(targetRight, bounds.minRight, rawMaxRight)

  // If both panes are open in a tight desktop viewport, shrink proportionally to preserve center readability.
  if (!leftCollapsed && !rightCollapsed) {
    const availableForSides = Math.max(0, safeContainer - minCenter)
    if (clampedLeft + clampedRight > availableForSides) {
      const tightFloor = Math.round(160 * uiScale)
      const tightLeft = Math.max(
        tightFloor,
        Math.floor(availableForSides * 0.48),
      )
      const tightRight = Math.max(tightFloor, availableForSides - tightLeft)
      return {
        leftWidth: tightLeft,
        rightWidth: tightRight,
        maxLeft: Math.max(bounds.minLeft, rawMaxLeft),
        maxRight: Math.max(bounds.minRight, rawMaxRight),
        minLeft: bounds.minLeft,
        minRight: bounds.minRight,
      }
    }
  }

  return {
    leftWidth: clampedLeft,
    rightWidth: clampedRight,
    maxLeft: rawMaxLeft,
    maxRight: rawMaxRight,
    minLeft: bounds.minLeft,
    minRight: bounds.minRight,
  }
}
