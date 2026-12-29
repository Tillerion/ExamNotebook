/**
 * Unified font whitelist registry, optical calibration profiles, presets, and
 * local HarmonyOS Sans SC availability probe (zero bundled HarmonyOS binaries).
 */

export const HARMONYOS_DOWNLOAD_URL =
  "https://developer.huawei.com/consumer/cn/design/resource/"

export type ReadingZhFontId =
  | "wenyuan-serif"
  | "wenyuan-sans"
  | "wenyuan-rounded"
  | "harmonyos-sans"
  | "system-yahei"
  | "system-simsun"
  | "system-kaiti"

export type ReadingLatinFontId =
  | "serif-classic"
  | "outfit"
  | "google-sans"
  | "system-sans"
  | "mono-tabular"

export type UiZhFontId =
  | "wenyuan-sans"
  | "wenyuan-rounded"
  | "harmonyos-sans"
  | "system-yahei"

export type UiLatinFontId = "google-sans" | "outfit" | "system-sans"

export type ReadingWeight = 400 | 450 | 500

export const READING_WEIGHT_OPTIONS: readonly {
  value: ReadingWeight
  label: string
}[] = [
  { value: 400, label: "标准 400" },
  { value: 450, label: "稍厚 450" },
  { value: 500, label: "中等 500" },
] as const

export type ReadingZhWeightMode = "variable" | "static-multi" | "static-single"

export type FontPresetId = "academic" | "modern" | "soft" | "classic-exam"

export interface FontPreferenceSelection {
  readingZhFont: ReadingZhFontId
  readingLatinFont: ReadingLatinFontId
  uiZhFont: UiZhFontId
  uiLatinFont: UiLatinFontId
}

export interface ReadingZhFontOption {
  id: ReadingZhFontId
  label: string
  hint: string
  family: string
  synthesis: "none" | "auto"
  visualScale: number
  katexScale: number
  supportedWeights: readonly ReadingWeight[]
  weightMode: ReadingZhWeightMode
  requiresLocalProbe?: boolean
  probeFamily?: string
}

export interface ReadingLatinFontOption {
  id: ReadingLatinFontId
  label: string
  hint: string
  family: string
  tabularNumeric?: boolean
}

export interface UiZhFontOption {
  id: UiZhFontId
  label: string
  hint: string
  family: string
  requiresLocalProbe?: boolean
  probeFamily?: string
}

export interface UiLatinFontOption {
  id: UiLatinFontId
  label: string
  hint: string
  family: string
}

export interface FontPresetDefinition {
  id: FontPresetId
  label: string
  hint: string
  selection: FontPreferenceSelection
}

export const READING_ZH_FONTS: readonly ReadingZhFontOption[] = [
  {
    id: "wenyuan-serif",
    label: "文渊宋体",
    hint: "出版级 · 原生 400/500/600/700 阶梯",
    family: '"SNWenYuanSerifSC", "WenYuan Serif SC", "Songti SC", "SimSun", serif',
    synthesis: "none",
    visualScale: 1.0,
    katexScale: 1.07,
    supportedWeights: [400, 500],
    weightMode: "static-multi",
  },
  {
    id: "wenyuan-sans",
    label: "文渊黑体",
    hint: "清晰锐利 · 可变字重无级调节",
    family: '"SNWenYuanSansSC", "WenYuan Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
    synthesis: "none",
    visualScale: 1.0,
    katexScale: 1.06,
    supportedWeights: [400, 450, 500],
    weightMode: "variable",
  },
  {
    id: "wenyuan-rounded",
    label: "文渊圆体",
    hint: "温润柔边 · 可变字重无级调节",
    family: '"SNWenYuanRoundedSC", "WenYuan Rounded SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
    synthesis: "none",
    visualScale: 1.0,
    katexScale: 1.06,
    supportedWeights: [400, 450, 500],
    weightMode: "variable",
  },
  {
    id: "harmonyos-sans",
    label: "鸿蒙黑体（本机）",
    hint: "优先调用本机已装鸿蒙黑体",
    family: '"HarmonyOS Sans SC", "SNWenYuanSansSC", "WenYuan Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif',
    synthesis: "none",
    visualScale: 1.0,
    katexScale: 1.06,
    supportedWeights: [400, 500],
    weightMode: "static-multi",
    requiresLocalProbe: true,
    probeFamily: "HarmonyOS Sans SC",
  },
  {
    id: "system-yahei",
    label: "微软雅黑 / 苹方",
    hint: "系统自带字体",
    family: '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif',
    synthesis: "none",
    visualScale: 1.0,
    katexScale: 1.06,
    supportedWeights: [400],
    weightMode: "static-single",
  },
  {
    id: "system-simsun",
    label: "宋体",
    hint: "传统考卷风格",
    family: '"Songti SC", "SimSun", "NSimSun", "STSong", serif',
    synthesis: "auto",
    visualScale: 1.0,
    katexScale: 1.05,
    supportedWeights: [400],
    weightMode: "static-single",
  },
  {
    id: "system-kaiti",
    label: "楷体",
    hint: "书卷手写感 · 自动 +6% 字面补偿",
    family: '"KaiTi", "STKaiti", "Kaiti SC", "BiauKai", serif',
    synthesis: "auto",
    visualScale: 1.06,
    katexScale: 1.02,
    supportedWeights: [400],
    weightMode: "static-single",
  },
] as const

export const READING_LATIN_FONTS: readonly ReadingLatinFontOption[] = [
  {
    id: "serif-classic",
    label: "Times New Roman",
    hint: "保留真斜体与书卷气",
    family: '"SNTimesNative", "SNTimesCompat", "Times New Roman", Times, Georgia',
  },
  {
    id: "outfit",
    label: "Outfit",
    hint: "现代利落 · 清晰数字",
    family: '"Outfit"',
  },
  {
    id: "google-sans",
    label: "Google Sans Text",
    hint: "均衡中性 · 屏幕友好",
    family: '"Google Sans Text"',
  },
  {
    id: "system-sans",
    label: "Segoe UI / SF Pro",
    hint: "跟随操作系统界面字形",
    family: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial',
  },
  {
    id: "mono-tabular",
    label: "Cascadia Mono / Consolas",
    hint: "表格与推导数字严格对齐",
    family: '"SNMonoLatin"',
    tabularNumeric: true,
  },
] as const

export const UI_ZH_FONTS: readonly UiZhFontOption[] = [
  {
    id: "wenyuan-sans",
    label: "文渊黑体",
    hint: "默认 · 清晰锐利",
    family: '"SNWenYuanSansSC", "WenYuan Sans SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
  },
  {
    id: "wenyuan-rounded",
    label: "文渊圆体",
    hint: "柔和轻盈界面观感",
    family: '"SNWenYuanRoundedSC", "WenYuan Rounded SC", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif',
  },
  {
    id: "harmonyos-sans",
    label: "鸿蒙黑体（本机）",
    hint: "本机已装优先，未装自动回退文渊黑体",
    family: '"HarmonyOS Sans SC", "SNWenYuanSansSC", "WenYuan Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif',
    requiresLocalProbe: true,
    probeFamily: "HarmonyOS Sans SC",
  },
  {
    id: "system-yahei",
    label: "微软雅黑 / 苹方",
    hint: "系统原生界面字体",
    family: '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif',
  },
] as const

export const UI_LATIN_FONTS: readonly UiLatinFontOption[] = [
  {
    id: "google-sans",
    label: "Google Sans Text",
    hint: "默认 · 延续经典界面观感",
    family: '"Google Sans Text"',
  },
  {
    id: "outfit",
    label: "Outfit",
    hint: "现代利落",
    family: '"Outfit"',
  },
  {
    id: "system-sans",
    label: "Segoe UI / SF Pro",
    hint: "跟随系统原生拉丁字母",
    family: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Helvetica Neue", Arial',
  },
] as const

export const FONT_DEFAULTS: FontPreferenceSelection = {
  readingZhFont: "wenyuan-serif",
  readingLatinFont: "serif-classic",
  uiZhFont: "wenyuan-sans",
  uiLatinFont: "google-sans",
}

export const FONT_PRESETS: readonly FontPresetDefinition[] = [
  {
    id: "academic",
    label: "学术出版",
    hint: "文渊宋体 + Times New Roman · 默认",
    selection: {
      readingZhFont: "wenyuan-serif",
      readingLatinFont: "serif-classic",
      uiZhFont: "wenyuan-sans",
      uiLatinFont: "google-sans",
    },
  },
  {
    id: "modern",
    label: "现代利落",
    hint: "文渊黑体 + Outfit",
    selection: {
      readingZhFont: "wenyuan-sans",
      readingLatinFont: "outfit",
      uiZhFont: "wenyuan-sans",
      uiLatinFont: "outfit",
    },
  },
  {
    id: "soft",
    label: "温润护眼",
    hint: "文渊圆体 + Outfit",
    selection: {
      readingZhFont: "wenyuan-rounded",
      readingLatinFont: "outfit",
      uiZhFont: "wenyuan-rounded",
      uiLatinFont: "outfit",
    },
  },
  {
    id: "classic-exam",
    label: "传统考卷",
    hint: "宋体 + 微软雅黑",
    selection: {
      readingZhFont: "system-simsun",
      readingLatinFont: "serif-classic",
      uiZhFont: "system-yahei",
      uiLatinFont: "system-sans",
    },
  },
] as const

const READING_ZH_MAP = new Map<ReadingZhFontId, ReadingZhFontOption>(
  READING_ZH_FONTS.map((opt) => [opt.id, opt]),
)
const READING_LATIN_MAP = new Map<ReadingLatinFontId, ReadingLatinFontOption>(
  READING_LATIN_FONTS.map((opt) => [opt.id, opt]),
)
const UI_ZH_MAP = new Map<UiZhFontId, UiZhFontOption>(
  UI_ZH_FONTS.map((opt) => [opt.id, opt]),
)
const UI_LATIN_MAP = new Map<UiLatinFontId, UiLatinFontOption>(
  UI_LATIN_FONTS.map((opt) => [opt.id, opt]),
)

export function isReadingZhFont(value: unknown): value is ReadingZhFontId {
  return typeof value === "string" && READING_ZH_MAP.has(value as ReadingZhFontId)
}

export function isReadingLatinFont(value: unknown): value is ReadingLatinFontId {
  return typeof value === "string" && READING_LATIN_MAP.has(value as ReadingLatinFontId)
}

export function isUiZhFont(value: unknown): value is UiZhFontId {
  return typeof value === "string" && UI_ZH_MAP.has(value as UiZhFontId)
}

export function isUiLatinFont(value: unknown): value is UiLatinFontId {
  return typeof value === "string" && UI_LATIN_MAP.has(value as UiLatinFontId)
}

export function isReadingWeight(value: unknown): value is ReadingWeight {
  return value === 400 || value === 450 || value === 500
}

export interface ResolvedReadingWeight {
  preferred: ReadingWeight | undefined
  effective: ReadingWeight | undefined
  supported: readonly ReadingWeight[]
  weightMode: ReadingZhWeightMode
  snapped: boolean
  reason: string
}

/**
 * Separates user-saved readingWeight preference from the effective rendered weight
 * for the active Chinese reading font. Never erases the saved preference when
 * switching to a single-weight font, and never requests synthetic fake bold.
 */
export function resolveReadingWeight(
  readingZhFont: ReadingZhFontId,
  preferred?: ReadingWeight,
): ResolvedReadingWeight {
  const opt = getReadingZhFontOption(readingZhFont)
  const supported = opt.supportedWeights
  const weightMode = opt.weightMode

  if (preferred === undefined || !isReadingWeight(preferred)) {
    const reason =
      weightMode === "static-single"
        ? `当前字体「${opt.label}」仅含标准字重 400（不启用假加粗）`
        : weightMode === "variable"
          ? "当前默认（对话/笔记 400 · 教材/测验 500），支持 400 / 450 / 500 连续调节"
          : `当前默认（对话/笔记 400 · 教材/测验 500），「${opt.label}」原生支持 400 / 500`
    return {
      preferred: undefined,
      effective: undefined,
      supported,
      weightMode,
      snapped: false,
      reason,
    }
  }

  if (supported.includes(preferred)) {
    const detail =
      weightMode === "variable"
        ? "可变字体无级渲染"
        : weightMode === "static-multi"
          ? `「${opt.label}」原生分片渲染`
          : `「${opt.label}」标准字重`
    return {
      preferred,
      effective: preferred,
      supported,
      weightMode,
      snapped: false,
      reason: `偏好 ${preferred} → 生效 ${preferred}（${detail}）`,
    }
  }

  if (preferred === 450 && supported.includes(500)) {
    return {
      preferred,
      effective: 500,
      supported,
      weightMode,
      snapped: true,
      reason: `偏好 450 → 生效 500（「${opt.label}」原生 400 / 500，切回可变字体自动恢复 450）`,
    }
  }

  return {
    preferred,
    effective: 400,
    supported,
    weightMode,
    snapped: true,
    reason: `偏好 ${preferred} → 生效 400（「${opt.label}」仅含标准字重，不启用假加粗；切回支持字体自动恢复）`,
  }
}

export function normalizeFontPreferences(
  raw: Partial<Record<keyof FontPreferenceSelection, unknown>> | null | undefined,
): FontPreferenceSelection {
  return {
    readingZhFont: isReadingZhFont(raw?.readingZhFont)
      ? raw.readingZhFont
      : FONT_DEFAULTS.readingZhFont,
    readingLatinFont: isReadingLatinFont(raw?.readingLatinFont)
      ? raw.readingLatinFont
      : FONT_DEFAULTS.readingLatinFont,
    uiZhFont: isUiZhFont(raw?.uiZhFont)
      ? raw.uiZhFont
      : FONT_DEFAULTS.uiZhFont,
    uiLatinFont: isUiLatinFont(raw?.uiLatinFont)
      ? raw.uiLatinFont
      : FONT_DEFAULTS.uiLatinFont,
  }
}

export function matchFontPreset(
  prefs: FontPreferenceSelection,
): FontPresetId | "custom" {
  const safe = normalizeFontPreferences(prefs)
  for (const preset of FONT_PRESETS) {
    const s = preset.selection
    if (
      s.readingZhFont === safe.readingZhFont &&
      s.readingLatinFont === safe.readingLatinFont &&
      s.uiZhFont === safe.uiZhFont &&
      s.uiLatinFont === safe.uiLatinFont
    ) {
      return preset.id
    }
  }
  return "custom"
}

export function getReadingZhFontOption(id: ReadingZhFontId): ReadingZhFontOption {
  return READING_ZH_MAP.get(id) ?? READING_ZH_MAP.get(FONT_DEFAULTS.readingZhFont)!
}

export function getReadingLatinFontOption(id: ReadingLatinFontId): ReadingLatinFontOption {
  return READING_LATIN_MAP.get(id) ?? READING_LATIN_MAP.get(FONT_DEFAULTS.readingLatinFont)!
}

export function getUiZhFontOption(id: UiZhFontId): UiZhFontOption {
  return UI_ZH_MAP.get(id) ?? UI_ZH_MAP.get(FONT_DEFAULTS.uiZhFont)!
}

export function getUiLatinFontOption(id: UiLatinFontId): UiLatinFontOption {
  return UI_LATIN_MAP.get(id) ?? UI_LATIN_MAP.get(FONT_DEFAULTS.uiLatinFont)!
}

/**
 * Resolve all CSS custom properties for dual-zone typography + optical calibration.
 * Only whitelisted catalog entries can ever be emitted; raw strings are never concatenated.
 */
export function getFontPreferenceCssVars(
  prefs: Partial<FontPreferenceSelection & { readingWeight?: ReadingWeight }>,
): Record<string, string> {
  const safe = normalizeFontPreferences(prefs)
  const rZh = getReadingZhFontOption(safe.readingZhFont)
  const rLat = getReadingLatinFontOption(safe.readingLatinFont)
  const uZh = getUiZhFontOption(safe.uiZhFont)
  const uLat = getUiLatinFontOption(safe.uiLatinFont)
  const safeWeight = isReadingWeight(prefs.readingWeight) ? prefs.readingWeight : undefined
  const resolvedWeight = resolveReadingWeight(safe.readingZhFont, safeWeight)

  const readingStack = `${rLat.family}, ${rZh.family}`
  const uiStack = `${uLat.family}, ${uZh.family}`

  const vars: Record<string, string> = {
    "--sn-font-serif": readingStack,
    "--sn-font-book-serif": readingStack,
    "--sn-font-sans": uiStack,
    "--sn-reading-font-synthesis": rZh.synthesis,
    "--sn-reading-font-scale": String(rZh.visualScale),
    "--sn-katex-scale": String(rZh.katexScale),
    "--sn-reading-font-numeric": rLat.tabularNumeric ? "tabular-nums" : "normal",
  }
  if (resolvedWeight.preferred !== undefined && resolvedWeight.effective !== undefined) {
    vars["--sn-reading-weight"] = String(resolvedWeight.preferred)
    vars["--sn-reading-weight-effective"] = String(resolvedWeight.effective)
  }
  return vars
}

const localFontProbeCache = new Map<string, boolean>()

export function resetLocalFontProbeCache(): void {
  localFontProbeCache.clear()
}

/**
 * Side-effect-free client probe checking whether a system font is locally installed.
 * Combines document.fonts.check guard with offscreen Canvas width delta across generic bases.
 * Degrades cleanly to `false` in jsdom / SSR / restricted canvas environments.
 */
export function detectLocalFontAvailable(familyName: string): boolean {
  const clean = familyName.trim()
  if (!clean || /["'\\;{}]/.test(clean)) return false
  if (localFontProbeCache.has(clean)) {
    return localFontProbeCache.get(clean)!
  }
  if (typeof document === "undefined") return false

  try {
    const fontSet = (document as Document & { fonts?: FontFaceSet }).fonts
    if (fontSet && typeof fontSet.check === "function") {
      try {
        if (!fontSet.check(`16px "${clean}"`)) {
          localFontProbeCache.set(clean, false)
          return false
        }
      } catch {
        // Continue to canvas probe if fonts.check throws
      }
    }

    const canvas = document.createElement("canvas")
    if (!canvas || typeof canvas.getContext !== "function") {
      localFontProbeCache.set(clean, false)
      return false
    }
    const ctx = canvas.getContext("2d")
    if (!ctx || typeof ctx.measureText !== "function") {
      localFontProbeCache.set(clean, false)
      return false
    }

    const samples = [
      "永国测试鸿蒙黑体，。！？",
      "mmmmmmmmmmlli1089W@#%",
    ]
    const bases = ["monospace", "sans-serif", "serif"]
    let detected = false

    for (const base of bases) {
      for (const text of samples) {
        ctx.font = `72px ${base}`
        const baseWidth = ctx.measureText(text).width
        ctx.font = `72px "${clean}", ${base}`
        const testWidth = ctx.measureText(text).width
        if (
          Number.isFinite(baseWidth) &&
          Number.isFinite(testWidth) &&
          Math.abs(testWidth - baseWidth) > 0.5
        ) {
          detected = true
          break
        }
      }
      if (detected) break
    }

    localFontProbeCache.set(clean, detected)
    return detected
  } catch {
    localFontProbeCache.set(clean, false)
    return false
  }
}

export function detectHarmonyOsSansAvailable(): boolean {
  return detectLocalFontAvailable("HarmonyOS Sans SC")
}
