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

const DARK_RAIL: RgbColor = { r: 24, g: 24, b: 24 } // #181818
const DARK_CANVAS: RgbColor = { r: 31, g: 31, b: 31 } // #1f1f1f
const DARK_ELEVATED: RgbColor = { r: 37, g: 37, b: 38 } // #252526
const DARK_PAPER_MAX: RgbColor = { r: 47, g: 41, b: 32 } // #2f2920 (brightest dark reading paper)

const INK_WHITE: RgbColor = { r: 255, g: 255, b: 255 }
const INK_DARK: RgbColor = { r: 17, g: 21, b: 24 } // #111518

export interface OklabColor {
  L: number
  a: number
  b: number
}

export interface OklchColor {
  L: number
  C: number
  H: number
}

function srgbChannelToLinear(channel8: number): number {
  const s = Math.max(0, Math.min(255, channel8)) / 255
  return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
}

function linearToSrgbChannel(linear: number): number {
  const clamped = Math.max(0, Math.min(1, linear))
  const s = clamped <= 0.0031308 ? 12.92 * clamped : 1.055 * clamped ** (1 / 2.4) - 0.055
  return Math.max(0, Math.min(255, Math.round(s * 255)))
}

export function rgbToOklab(rgb: RgbColor): OklabColor {
  const r = srgbChannelToLinear(rgb.r)
  const g = srgbChannelToLinear(rgb.g)
  const b = srgbChannelToLinear(rgb.b)

  const l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
  const m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
  const s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

  const l_ = Math.cbrt(Math.max(0, l))
  const m_ = Math.cbrt(Math.max(0, m))
  const s_ = Math.cbrt(Math.max(0, s))

  return {
    L: 0.2104542553 * l_ + 0.793617785 * m_ - 0.0040720468 * s_,
    a: 1.9779984951 * l_ - 2.428592205 * m_ + 0.4505937099 * s_,
    b: 0.0259040371 * l_ + 0.7827717662 * m_ - 0.808675766 * s_,
  }
}

export function oklabToOklch(lab: OklabColor): OklchColor {
  const C = Math.hypot(lab.a, lab.b)
  const H = C < 1e-6 ? 0 : ((Math.atan2(lab.b, lab.a) * 180) / Math.PI + 360) % 360
  return { L: lab.L, C, H }
}

export function rgbToOklch(rgb: RgbColor): OklchColor {
  return oklabToOklch(rgbToOklab(rgb))
}

function oklabToLinearRgb(lab: OklabColor): [number, number, number] {
  const l_ = lab.L + 0.3963377774 * lab.a + 0.2158037573 * lab.b
  const m_ = lab.L - 0.1055613458 * lab.a - 0.0638541728 * lab.b
  const s_ = lab.L - 0.0894841775 * lab.a - 1.291485548 * lab.b

  const l = l_ * l_ * l_
  const m = m_ * m_ * m_
  const s = s_ * s_ * s_

  const r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
  const g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
  const b = -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s
  return [r, g, b]
}

function isLinearRgbInGamut(r: number, g: number, b: number): boolean {
  const eps = 1e-6
  return r >= -eps && g >= -eps && b >= -eps && r <= 1 + eps && g <= 1 + eps && b <= 1 + eps
}

/**
 * Converts OKLCH to sRGB with hue-preserving chroma binary-search gamut clipping.
 */
export function oklchToRgb(lch: OklchColor): RgbColor {
  const L = Number.isFinite(lch.L) ? Math.max(0, Math.min(1, lch.L)) : 0.5
  const C = Number.isFinite(lch.C) ? Math.max(0, lch.C) : 0
  const H = Number.isFinite(lch.H) ? ((lch.H % 360) + 360) % 360 : 0

  if (C < 1e-6) {
    const [r, g, b] = oklabToLinearRgb({ L, a: 0, b: 0 })
    return {
      r: linearToSrgbChannel(r),
      g: linearToSrgbChannel(g),
      b: linearToSrgbChannel(b),
    }
  }

  const rad = (H * Math.PI) / 180
  const cosH = Math.cos(rad)
  const sinH = Math.sin(rad)

  let [r, g, b] = oklabToLinearRgb({ L, a: C * cosH, b: C * sinH })
  if (!isLinearRgbInGamut(r, g, b)) {
    let lo = 0
    let hi = C
    for (let i = 0; i < 20; i += 1) {
      const mid = (lo + hi) / 2
      const [mr, mg, mb] = oklabToLinearRgb({ L, a: mid * cosH, b: mid * sinH })
      if (isLinearRgbInGamut(mr, mg, mb)) {
        lo = mid
      } else {
        hi = mid
      }
    }
    ;[r, g, b] = oklabToLinearRgb({ L, a: lo * cosH, b: lo * sinH })
  }

  return {
    r: linearToSrgbChannel(r),
    g: linearToSrgbChannel(g),
    b: linearToSrgbChannel(b),
  }
}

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

  if (themeMode === "light") {
    const neutralTarget = LIGHT_DARK_TARGET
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

  // Dark mode: OKLCH hue-preserving perceptual derivation against neutral charcoal surfaces
  const { L: L0, C: C0, H: H0 } = rgbToOklch(base)
  const achromatic = C0 < 0.015
  const H = achromatic ? 0 : H0

  // 1. Text / icon / border accent: lift L in OKLCH for WCAG >= 4.6:1 while taming neon chroma
  const accentC = achromatic ? 0 : C0 > 0.14 ? Math.min(C0 * 0.88, 0.19) : C0
  const accentPassesSurfaces = (c: RgbColor, soft?: RgbColor) =>
    contrastRatio(c, DARK_RAIL) >= 4.6 &&
    contrastRatio(c, DARK_CANVAS) >= 4.6 &&
    contrastRatio(c, DARK_ELEVATED) >= 4.6 &&
    contrastRatio(c, DARK_PAPER_MAX) >= 4.6 &&
    (!soft || contrastRatio(c, soft) >= 4.6)

  let accentL = Math.max(L0, 0.5)
  let accentRgb = oklchToRgb({ L: accentL, C: accentC, H })
  if (!accentPassesSurfaces(accentRgb)) {
    let lo = accentL
    let hi = 0.97
    let bestL = hi
    for (let i = 0; i < 22; i += 1) {
      const mid = (lo + hi) / 2
      if (accentPassesSurfaces(oklchToRgb({ L: mid, C: accentC, H }))) {
        bestL = mid
        hi = mid
      } else {
        lo = mid
      }
    }
    accentL = bestL
    accentRgb = oklchToRgb({ L: accentL, C: accentC, H })
  }

  // 2. Soft selected tint on neutral DARK_CANVAS (#1f1f1f)
  const softBg = mixRgb(DARK_CANVAS, accentRgb, 0.16)
  if (!accentPassesSurfaces(accentRgb, softBg)) {
    let lo = accentL
    let hi = 0.97
    let bestL = hi
    for (let i = 0; i < 20; i += 1) {
      const mid = (lo + hi) / 2
      if (accentPassesSurfaces(oklchToRgb({ L: mid, C: accentC, H }), softBg)) {
        bestL = mid
        hi = mid
      } else {
        lo = mid
      }
    }
    accentL = bestL
    accentRgb = oklchToRgb({ L: accentL, C: accentC, H })
  }

  // 3. Solid primary button / switch fill:
  // Preserve rich saturated color + white ink (#ffffff) for medium/dark hues;
  // only switch to dark ink (#111518) for inherently bright high-luminance user colors (e.g. yellow/cyan/white).
  const fillC = achromatic ? 0 : Math.min(C0, 0.22)
  const preferDarkInk =
    contrastRatio(base, INK_DARK) >= 4.8 &&
    contrastRatio(base, INK_WHITE) < 3.8 &&
    L0 >= 0.64

  let fillL: number
  let fillRgb: RgbColor
  let hoverRgb: RgbColor
  let inkHex: string

  if (preferDarkInk) {
    inkHex = "#111518"
    fillL = L0
    fillRgb = oklchToRgb({ L: fillL, C: fillC, H })
    if (
      contrastRatio(fillRgb, INK_DARK) < 4.6 ||
      contrastRatio(fillRgb, DARK_ELEVATED) < 3.05
    ) {
      let lo = fillL
      let hi = 0.95
      let bestL = hi
      for (let i = 0; i < 20; i += 1) {
        const mid = (lo + hi) / 2
        const cand = oklchToRgb({ L: mid, C: fillC, H })
        if (contrastRatio(cand, INK_DARK) >= 4.6 && contrastRatio(cand, DARK_ELEVATED) >= 3.05) {
          bestL = mid
          hi = mid
        } else {
          lo = mid
        }
      }
      fillL = bestL
      fillRgb = oklchToRgb({ L: fillL, C: fillC, H })
    }
    const brightHover = oklchToRgb({ L: Math.min(0.96, fillL + 0.05), C: fillC, H })
    hoverRgb =
      contrastRatio(brightHover, INK_DARK) >= 4.5 && rgbToHex(brightHover) !== rgbToHex(fillRgb)
        ? brightHover
        : oklchToRgb({ L: Math.max(0.66, fillL - 0.05), C: fillC, H })
  } else {
    inkHex = "#ffffff"
    // Upper lightness bound keeping white text WCAG >= 4.55:1
    let loW = 0.3
    let hiW = 0.82
    let maxLForWhite = 0.3
    for (let i = 0; i < 22; i += 1) {
      const mid = (loW + hiW) / 2
      if (contrastRatio(oklchToRgb({ L: mid, C: fillC, H }), INK_WHITE) >= 4.55) {
        maxLForWhite = mid
        loW = mid
      } else {
        hiW = mid
      }
    }

    // Gently lift very dark colors in OKLCH so they pop cleanly against #252526 while keeping white ink
    fillL = Math.min(Math.max(L0, 0.48), maxLForWhite)
    fillRgb = oklchToRgb({ L: fillL, C: fillC, H })
    if (contrastRatio(fillRgb, DARK_ELEVATED) < 3.02) {
      let loE = fillL
      let hiE = maxLForWhite
      let bestE = maxLForWhite
      for (let i = 0; i < 20; i += 1) {
        const mid = (loE + hiE) / 2
        if (contrastRatio(oklchToRgb({ L: mid, C: fillC, H }), DARK_ELEVATED) >= 3.02) {
          bestE = mid
          hiE = mid
        } else {
          loE = mid
        }
      }
      fillL = bestE
      fillRgb = oklchToRgb({ L: fillL, C: fillC, H })
    }

    // Hover: brighten slightly in OKLCH (+0.055 L max) while strictly maintaining >= 4.5:1 white text contrast
    let loH = fillL
    let hiH = Math.min(0.86, fillL + 0.055)
    let hoverL = fillL
    for (let i = 0; i < 18; i += 1) {
      const mid = (loH + hiH) / 2
      if (contrastRatio(oklchToRgb({ L: mid, C: fillC, H }), INK_WHITE) >= 4.5) {
        hoverL = mid
        loH = mid
      } else {
        hiH = mid
      }
    }
    hoverRgb = oklchToRgb({ L: hoverL, C: fillC, H })
    if (rgbToHex(hoverRgb) === rgbToHex(fillRgb)) {
      hoverRgb = oklchToRgb({ L: Math.max(0.32, fillL - 0.035), C: fillC, H })
    }
  }

  return {
    inputHex: safeHex,
    accent: rgbToHex(accentRgb),
    accentFill: rgbToHex(fillRgb),
    accentFillHover: rgbToHex(hoverRgb),
    accentSoft: rgbToHex(softBg),
    accentInk: inkHex,
  }
}
