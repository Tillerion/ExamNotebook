import type { ThemeMode } from "./preferences"

export interface RgbColor {
  r: number
  g: number
  b: number
}

export interface CustomAccentTokens {
  inputHex: string
  accent: string
  accentFill: string
  accentFillHover: string
  accentSoft: string
  accentInk: string
}

export interface AccentPresetSwatch {
  hex: string
  label: string
}

export const CUSTOM_ACCENT_SWATCHES: readonly AccentPresetSwatch[] = [
  { hex: "#0f766e", label: "深海青" },
  { hex: "#2563eb", label: "晴空蓝" },
  { hex: "#b45309", label: "琥珀棕" },
  { hex: "#be123c", label: "绛莓红" },
  { hex: "#4338ca", label: "靛青" },
  { hex: "#334155", label: "石墨灰" },
]

const HEX_COLOR_RE = /^#?[0-9a-fA-F]{6}$/

const LIGHT_RAIL: RgbColor = { r: 246, g: 237, b: 216 } // darkest light reading paper
const LIGHT_CANVAS: RgbColor = { r: 250, g: 251, b: 250 } // #fafbfa
const LIGHT_ELEVATED: RgbColor = { r: 255, g: 255, b: 255 } // #ffffff
const LIGHT_DARK_TARGET: RgbColor = { r: 22, g: 33, b: 30 } // #16211e

const DARK_RAIL: RgbColor = { r: 20, g: 24, b: 27 } // #14181b
const DARK_CANVAS: RgbColor = { r: 26, g: 31, b: 35 } // #1a1f23
const DARK_ELEVATED: RgbColor = { r: 47, g: 41, b: 32 } // brightest dark reading paper
const DARK_LIGHT_TARGET: RgbColor = { r: 237, g: 241, b: 244 } // #edf1f4

const INK_WHITE: RgbColor = { r: 255, g: 255, b: 255 }
const INK_DARK: RgbColor = { r: 17, g: 21, b: 24 } // #111518

export function normalizeHexColor(value: unknown): string | null {
  if (typeof value !== "string") return null
  const trimmed = value.trim()
  if (!HEX_COLOR_RE.test(trimmed)) return null
  const body = trimmed.startsWith("#") ? trimmed.slice(1) : trimmed
  return `#${body.toLowerCase()}`
}

export function isValidHexColor(value: unknown): value is string {
  return typeof value === "string" && /^#[0-9a-fA-F]{6}$/.test(value.trim())
}

export function parseHexRgb(hex: string): RgbColor | null {
  const normalized = normalizeHexColor(hex)
  if (!normalized) return null
  return {
    r: Number.parseInt(normalized.slice(1, 3), 16),
    g: Number.parseInt(normalized.slice(3, 5), 16),
    b: Number.parseInt(normalized.slice(5, 7), 16),
  }
}

export function rgbToHex(rgb: RgbColor): string {
  const clampByte = (v: number) => Math.max(0, Math.min(255, Math.round(v)))
  const toHex = (v: number) => clampByte(v).toString(16).padStart(2, "0")
  return `#${toHex(rgb.r)}${toHex(rgb.g)}${toHex(rgb.b)}`
}

function toLinearChannel(channel8: number): number {
  const s = channel8 / 255
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
}

export function relativeLuminance(rgb: RgbColor): number {
  const r = toLinearChannel(rgb.r)
  const g = toLinearChannel(rgb.g)
  const b = toLinearChannel(rgb.b)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

export function contrastRatio(a: RgbColor, b: RgbColor): number {
  const la = relativeLuminance(a)
  const lb = relativeLuminance(b)
  const lighter = Math.max(la, lb)
  const darker = Math.min(la, lb)
  return (lighter + 0.05) / (darker + 0.05)
}

function mixRgb(a: RgbColor, b: RgbColor, t: number): RgbColor {
  const ratio = Math.max(0, Math.min(1, t))
  return {
    r: Math.round(a.r + (b.r - a.r) * ratio),
    g: Math.round(a.g + (b.g - a.g) * ratio),
    b: Math.round(a.b + (b.b - a.b) * ratio),
  }
}

function isNearGrayscale(rgb: RgbColor): boolean {
  return Math.max(rgb.r, rgb.g, rgb.b) - Math.min(rgb.r, rgb.g, rgb.b) < 12
}

function adjustToward(
  base: RgbColor,
  target: RgbColor,
  predicate: (candidate: RgbColor) => boolean,
): RgbColor {
  if (predicate(base)) return base
  let low = 0
  let high = 1
  let best = target
  for (let i = 0; i < 18; i += 1) {
    const mid = (low + high) / 2
    const candidate = mixRgb(base, target, mid)
    if (predicate(candidate)) {
      best = candidate
      high = mid
    } else {
      low = mid
    }
  }
  return best
}

function pickBestInk(bg: RgbColor): { ink: RgbColor; hex: string; ratio: number } {
  const whiteRatio = contrastRatio(bg, INK_WHITE)
  const darkRatio = contrastRatio(bg, INK_DARK)
  if (whiteRatio >= darkRatio) {
    return { ink: INK_WHITE, hex: "#ffffff", ratio: whiteRatio }
  }
  return { ink: INK_DARK, hex: "#111518", ratio: darkRatio }
}

/**
 * Derives WCAG-readable theme tokens for any validated #rrggbb accent color
 * in both light and dark modes without altering semantic danger/warn tokens.
 */
export function deriveCustomAccentTokens(
  rawHex: string,
  themeMode: Exclude<ThemeMode, "system">,
): CustomAccentTokens {
  const safeHex = normalizeHexColor(rawHex) ?? "#145c52"
  const base = parseHexRgb(safeHex)!
  const neutralTarget = themeMode === "light" ? LIGHT_DARK_TARGET : DARK_LIGHT_TARGET

  if (themeMode === "light") {
    // Soft tint against white/canvas for active tabs & pills
    const softSeed = isNearGrayscale(base) ? { r: 74, g: 85, b: 82 } : base
    const softBg = mixRgb(LIGHT_ELEVATED, softSeed, 0.13)
    const accentTarget = isNearGrayscale(base) ? { r: 58, g: 68, b: 65 } : neutralTarget

    const accentRgb = adjustToward(
      base,
      accentTarget,
      (c) =>
        contrastRatio(c, LIGHT_RAIL) >= 4.6 &&
        contrastRatio(c, LIGHT_CANVAS) >= 4.6 &&
        contrastRatio(c, softBg) >= 4.5,
    )

    // Primary button fill: distinct from #fafbfa/#ffffff (>= 3:1) and readable ink (>= 4.5:1)
    const fillTarget = isNearGrayscale(base) ? { r: 52, g: 61, b: 58 } : neutralTarget
    const fillRgb = adjustToward(
      base,
      fillTarget,
      (c) =>
        contrastRatio(c, LIGHT_CANVAS) >= 3.05 &&
        contrastRatio(c, LIGHT_ELEVATED) >= 3.05 &&
        pickBestInk(c).ratio >= 4.5,
    )

    const bestInk = pickBestInk(fillRgb)
    const hoverTarget = bestInk.hex === "#ffffff" ? INK_DARK : INK_WHITE
    const hoverRgb = adjustToward(
      mixRgb(fillRgb, hoverTarget, 0.16),
      fillTarget,
      (c) => contrastRatio(c, bestInk.ink) >= 4.5,
    )

    return {
      inputHex: safeHex,
      accent: rgbToHex(accentRgb),
      accentFill: rgbToHex(fillRgb),
      accentFillHover: rgbToHex(hoverRgb),
      accentSoft: rgbToHex(softBg),
      accentInk: bestInk.hex,
    }
  }

  // Dark mode
  const accentTarget = isNearGrayscale(base) ? { r: 222, g: 230, b: 235 } : DARK_LIGHT_TARGET
  const accentRgb = adjustToward(
    base,
    accentTarget,
    (c) =>
      contrastRatio(c, DARK_ELEVATED) >= 4.6 &&
      contrastRatio(c, DARK_CANVAS) >= 4.6 &&
      contrastRatio(c, DARK_RAIL) >= 4.6,
  )

  const softBg = mixRgb(DARK_CANVAS, accentRgb, 0.18)
  const finalAccentRgb = adjustToward(
    accentRgb,
    accentTarget,
    (c) => contrastRatio(c, softBg) >= 4.5 && contrastRatio(c, DARK_ELEVATED) >= 4.6,
  )

  const fillTarget = isNearGrayscale(base) ? { r: 214, g: 222, b: 228 } : DARK_LIGHT_TARGET
  const fillRgb = adjustToward(
    base,
    fillTarget,
    (c) =>
      contrastRatio(c, DARK_ELEVATED) >= 3.05 &&
      contrastRatio(c, DARK_CANVAS) >= 3.05 &&
      pickBestInk(c).ratio >= 4.5,
  )

  const bestInk = pickBestInk(fillRgb)
  const hoverTarget = bestInk.hex === "#ffffff" ? INK_WHITE : INK_DARK
  const hoverRgb = adjustToward(
    mixRgb(fillRgb, hoverTarget, 0.14),
    fillTarget,
    (c) => contrastRatio(c, bestInk.ink) >= 4.5,
  )

  return {
    inputHex: safeHex,
    accent: rgbToHex(finalAccentRgb),
    accentFill: rgbToHex(fillRgb),
    accentFillHover: rgbToHex(hoverRgb),
    accentSoft: rgbToHex(softBg),
    accentInk: bestInk.hex,
  }
}
