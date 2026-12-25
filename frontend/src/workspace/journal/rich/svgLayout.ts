/** Pure geometric & typographic layout utilities for publication-grade SVG diagrams. */

export interface Point2D {
  x: number
  y: number
}

export interface NiceAxisResult {
  min: number
  max: number
  step: number
  ticks: number[]
}

/**
 * Compute clean human-friendly axis bounds and ticks aligned to 1, 2, 2.5, 5 × 10^n.
 */
export function computeNiceAxis(
  rawMin: number,
  rawMax: number,
  targetTicks = 5,
): NiceAxisResult {
  const lo = Number.isFinite(rawMin) ? rawMin : 0
  let hi = Number.isFinite(rawMax) ? rawMax : lo + 10
  if (hi <= lo) {
    hi = lo + 10
  }
  const span = hi - lo
  const intervals = Number.isFinite(targetTicks) ? Math.min(9, Math.max(2, targetTicks - 1)) : 4
  const roughStep = span / intervals
  const magnitude = Math.pow(10, Math.floor(Math.log10(roughStep)))
  const residual = roughStep / magnitude

  let niceFactor: number
  if (residual <= 1.05) niceFactor = 1
  else if (residual <= 2.1) niceFactor = 2
  else if (residual <= 2.6) niceFactor = 2.5
  else if (residual <= 5.2) niceFactor = 5
  else niceFactor = 10

  const step = niceFactor * magnitude
  const niceMin = Math.floor(lo / step + 1e-9) * step
  const niceMax = Math.ceil(hi / step - 1e-9) * step

  const ticks: number[] = []
  const count = Math.min(12, Math.round((niceMax - niceMin) / step) + 1)
  for (let i = 0; i < count; i++) {
    const val = niceMin + i * step
    // Normalize -0 and floating point dust (e.g. 0.30000000000000004)
    const cleaned = Math.abs(val) < step * 1e-6 ? 0 : Number(val.toPrecision(16))
    ticks.push(cleaned)
  }
  return {
    min: ticks[0] ?? niceMin,
    max: ticks[ticks.length - 1] ?? niceMax,
    step,
    ticks,
  }
}

export function formatNiceTick(value: number): string {
  if (value === 0) return "0"
  if (Math.abs(value) < 0.01 || Math.abs(value) >= 1e7) {
    return value.toExponential(2).replace(/\.?0+e/, "e")
  }
  return String(Number(value.toPrecision(7)))
}

/**
 * Fritsch–Carlson Monotone Cubic Hermite spline for smooth, overshoot-free curves.
 * Falls back to crisp straight polylines for 2-point lines, vertical/horizontal reference
 * lines, or non-monotone X point sequences.
 */
export function buildMonotoneCubicPath(points: readonly Point2D[]): string {
  if (points.length === 0) return ""
  if (points.length === 1) {
    return `M${points[0].x.toFixed(1)},${points[0].y.toFixed(1)}`
  }

  let strictlyIncreasingX = points.length >= 3
  if (strictlyIncreasingX) {
    for (let i = 1; i < points.length; i++) {
      if (points[i].x <= points[i - 1].x + 0.25) {
        strictlyIncreasingX = false
        break
      }
    }
  }

  const horizontal = points.every((point) => point.y === points[0].y)
  if (!strictlyIncreasingX || horizontal) {
    return points
      .map(
        (p, idx) =>
          `${idx === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`,
      )
      .join(" ")
  }

  const n = points.length
  const dx: number[] = []
  const dy: number[] = []
  const slopes: number[] = []
  for (let i = 0; i < n - 1; i++) {
    const dxi = points[i + 1].x - points[i].x
    const dyi = points[i + 1].y - points[i].y
    dx.push(dxi)
    dy.push(dyi)
    slopes.push(dyi / dxi)
  }

  const tangents: number[] = new Array(n).fill(0)
  tangents[0] = slopes[0]
  tangents[n - 1] = slopes[n - 2]
  for (let i = 1; i < n - 1; i++) {
    if (slopes[i - 1] * slopes[i] <= 0) {
      tangents[i] = 0
    } else {
      tangents[i] =
        (3 * (dx[i - 1] + dx[i])) /
        ((2 * dx[i] + dx[i - 1]) / slopes[i - 1] +
          (dx[i] + 2 * dx[i - 1]) / slopes[i])
    }
  }

  // Fritsch–Carlson monotonicity clamp
  for (let i = 0; i < n - 1; i++) {
    const s = slopes[i]
    if (Math.abs(s) < 1e-9) {
      tangents[i] = 0
      tangents[i + 1] = 0
      continue
    }
    const alpha = tangents[i] / s
    const beta = tangents[i + 1] / s
    const hypot = Math.hypot(alpha, beta)
    if (hypot > 3) {
      const scale = 3 / hypot
      tangents[i] = scale * alpha * s
      tangents[i + 1] = scale * beta * s
    }
  }

  const parts = [`M${points[0].x.toFixed(1)},${points[0].y.toFixed(1)}`]
  for (let i = 0; i < n - 1; i++) {
    const p0 = points[i]
    const p1 = points[i + 1]
    const h = dx[i]
    const cx1 = p0.x + h / 3
    const cy1 = p0.y + (tangents[i] * h) / 3
    const cx2 = p1.x - h / 3
    const cy2 = p1.y - (tangents[i + 1] * h) / 3
    parts.push(
      `C${cx1.toFixed(1)},${cy1.toFixed(1)} ${cx2.toFixed(1)},${cy2.toFixed(1)} ${p1.x.toFixed(1)},${p1.y.toFixed(1)}`,
    )
  }
  return parts.join(" ")
}

export interface MathTextRun {
  text: string
  script?: "sub" | "sup"
}

export type SvgFontKind = "cjk" | "math_var" | "math_roman"

export interface StyledSvgRun {
  text: string
  script?: "sub" | "sup"
  fontKind: SvgFontKind
}

export const SVG_CJK_FONT_FAMILY =
  '"SNWenYuanSerifSC", "WenYuan Serif SC", "Source Han Serif SC", "Noto Serif SC", "STSong", "SimSun", "宋体", serif'
export const SVG_LATEX_ROMAN_FONT_FAMILY =
  '"KaTeX_Main", "Times New Roman", "Cambria Math", serif'
export const SVG_LATEX_MATH_FONT_FAMILY =
  '"KaTeX_Math", "KaTeX_Main", "Times New Roman", serif'

const CJK_CHAR_TEST = /[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]/
const ROMAN_NUMERAL_RE = /^(?:I|II|III|IV|V|VI|VII|VIII|IX|X)$/

/**
 * Split mixed Chinese + LaTeX math text into styled SVG tspan runs:
 * - CJK text -> standard Songti serif
 * - Single Latin math variables (e.g. q, P, Q, L, x, y, t) -> KaTeX_Math italic
 * - Digits, operators, multi-letter symbols (AVC, SMC, AP, MP) & Roman numerals -> KaTeX_Main upright
 */
export function tokenizeSvgMathText(raw: string): StyledSvgRun[] {
  const baseRuns = parseMathTextRuns(raw)
  const out: StyledSvgRun[] = []

  const splitIntoKinds = (
    text: string,
    script?: "sub" | "sup",
  ): StyledSvgRun[] => {
    const pieces: StyledSvgRun[] = []
    // Match contiguous CJK blocks, Latin words, numeric/operator sequences, or spaces
    const tokens =
      text.match(
        /[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]+|[A-Za-z]+|[0-9]+(?:\.[0-9]+)?|\s+|[^\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffefA-Za-z0-9\s]+/gu,
      ) ?? [text]
    for (const tok of tokens) {
      let fontKind: SvgFontKind
      if (CJK_CHAR_TEST.test(tok)) {
        fontKind = "cjk"
      } else if (/^[A-Za-z]+$/.test(tok)) {
        if (tok.length === 1 && !ROMAN_NUMERAL_RE.test(tok)) {
          fontKind = "math_var"
        } else {
          fontKind = "math_roman"
        }
      } else if (/^\s+$/.test(tok)) {
        fontKind = pieces.length > 0 ? pieces[pieces.length - 1].fontKind : "math_roman"
      } else {
        fontKind = "math_roman"
      }
      const prev = pieces[pieces.length - 1]
      if (prev && prev.fontKind === fontKind && prev.script === script) {
        prev.text += tok
      } else {
        pieces.push({ text: tok, script, fontKind })
      }
    }
    return pieces
  }

  for (const run of baseRuns) {
    out.push(...splitIntoKinds(run.text, run.script))
  }
  return out.length > 0 ? out : [{ text: raw, fontKind: "cjk" }]
}

/**
 * Derive a concise on-curve short label (e.g. "AVC", "SMC", "AP_L") from a curve's full legend name.
 */
export function deriveShortCurveLabel(name: string, explicitShort?: string | null): string {
  const direct = (explicitShort ?? "").trim()
  if (direct) return direct.slice(0, 16)
  const cleaned = name.trim()
  if (!cleaned) return ""
  if (cleaned.length <= 8 && !/[\u3400-\u9fff]/.test(cleaned)) {
    return cleaned
  }
  // Prefer embedded math/econ symbol with optional sub/sup like AP_L, MP_L, AVC, SMC, MC, MR, D, S, Q^*
  const symbolMatches = cleaned.match(
    /[A-Za-z]+(?:[_^](?:\{[^}]+\}|[A-Za-z0-9*+-])|[₀-₉ₗₖ⁰¹²³⁴⁵⁶⁷⁸⁹∗])*/g,
  )
  if (symbolMatches && symbolMatches.length > 0) {
    // Pick the most informative symbol (prefer uppercase/acronym or subscripted token)
    const ranked = [...symbolMatches].sort((a, b) => {
      const score = (s: string) =>
        (s.includes("_") || s.includes("^") ? 6 : 0) +
        (/^[A-Z]{2,8}(?:[^A-Za-z]|$)/.test(s) ? 8 : 0) +
        Math.min(4, s.length)
      return score(b) - score(a)
    })
    return ranked[0].slice(0, 14)
  }
  // Fallback for pure Chinese curve names: concise prefix before colon/punctuation
  const beforeColon = cleaned.split(/[：:（(]/)[0]?.trim() || cleaned
  return beforeColon.length <= 6 ? beforeColon : `${beforeColon.slice(0, 5)}…`
}

export interface PlacedCurveLabel {
  curveIndex: number
  label: string
  box: RectBox
  textX: number
  textY: number
}

/**
 * Place concise on-curve short labels right beside each non-vertical curve while avoiding
 * existing annotations, region badges, reference labels, and sibling curve labels.
 */
export function placeCurveShortLabels(
  curves: readonly {
    curveIndex: number
    label: string
    points: readonly Point2D[]
  }[],
  plotBounds: { left: number; right: number; top: number; bottom: number },
  obstacles: readonly RectBox[] = [],
): PlacedCurveLabel[] {
  const placed: PlacedCurveLabel[] = []
  const usedBoxes: RectBox[] = [...obstacles]

  for (const item of curves) {
    if (!item.label.trim() || item.points.length < 2) continue
    const textW = estimateTextWidthPx(item.label, 11.5)
    const boxW = Math.min(plotBounds.right - plotBounds.left - 12, Math.ceil(textW + 10))
    const boxH = 19

    const n = item.points.length
    const sampleIndices = Array.from(
      new Set([
        n - 1,
        Math.max(0, Math.floor((n - 1) * 0.85)),
        Math.max(0, Math.floor((n - 1) * 0.7)),
        Math.max(0, Math.floor((n - 1) * 0.5)),
        Math.max(0, Math.floor((n - 1) * 0.25)),
        0,
      ]),
    )

    const offsets: Array<{ dx: number; dy: number; pen: number }> = [
      { dx: 6, dy: -boxH / 2, pen: 0 }, // right of endpoint
      { dx: -boxW / 2, dy: -boxH - 6, pen: 1 }, // right above curve
      { dx: -boxW / 2, dy: 8, pen: 2 }, // right below curve
      { dx: -boxW - 6, dy: -boxH - 4, pen: 4 }, // upper-left
      { dx: -boxW - 6, dy: 6, pen: 5 }, // lower-left
      { dx: 8, dy: -boxH - 8, pen: 6 }, // upper-right
      { dx: 8, dy: 8, pen: 7 }, // lower-right
    ]

    let bestBox: RectBox | null = null
    let bestScore = Number.POSITIVE_INFINITY

    for (let orderRank = 0; orderRank < sampleIndices.length; orderRank++) {
      const ptIdx = sampleIndices[orderRank]
      const anchor = item.points[ptIdx]
      for (const off of offsets) {
        const rawX = anchor.x + off.dx
        const rawY = anchor.y + off.dy
        const clampedX = Math.max(
          plotBounds.left + 4,
          Math.min(plotBounds.right - boxW - 4, rawX),
        )
        const clampedY = Math.max(
          plotBounds.top + 4,
          Math.min(plotBounds.bottom - boxH - 4, rawY),
        )
        const box: RectBox = { x: clampedX, y: clampedY, w: boxW, h: boxH }

        let score = orderRank * 4 + off.pen
        score += (Math.abs(clampedX - rawX) + Math.abs(clampedY - rawY)) * 0.45
        for (const prev of usedBoxes) {
          score += overlapArea(box, prev, 4) * 6
        }
        // Slight penalty if sitting directly on top of another curve's sampled point
        for (const other of curves) {
          if (other.curveIndex === item.curveIndex) continue
          for (const op of other.points) {
            if (
              op.x >= box.x - 4 &&
              op.x <= box.x + box.w + 4 &&
              op.y >= box.y - 4 &&
              op.y <= box.y + box.h + 4
            ) {
              score += 18
            }
          }
        }
        if (score < bestScore) {
          bestScore = score
          bestBox = box
        }
      }
    }

    if (bestBox !== null) {
      usedBoxes.push(bestBox)
      placed.push({
        curveIndex: item.curveIndex,
        label: item.label,
        box: bestBox,
        textX: bestBox.x + 5,
        textY: bestBox.y + 13.5,
      })
    }
  }
  return placed
}

const SUBSCRIPT_MAP: Record<string, string> = {
  "₀": "0",
  "₁": "1",
  "₂": "2",
  "₃": "3",
  "₄": "4",
  "₅": "5",
  "₆": "6",
  "₇": "7",
  "₈": "8",
  "₉": "9",
  "ₗ": "L",
  "ₖ": "K",
}

const SUPERSCRIPT_MAP: Record<string, string> = {
  "⁰": "0",
  "¹": "1",
  "²": "2",
  "³": "3",
  "⁴": "4",
  "⁵": "5",
  "⁶": "6",
  "⁷": "7",
  "⁸": "8",
  "⁹": "9",
  "∗": "*",
}

/**
 * Parse math-style subscripts/superscripts like AP_L, MP_L, Q^*, U_0, P₁ into SVG tspan runs.
 */
export function parseMathTextRuns(raw: string): MathTextRun[] {
  const runs: MathTextRun[] = []
  let plain = ""
  const flushPlain = () => {
    if (plain) {
      runs.push({ text: plain })
      plain = ""
    }
  }

  let i = 0
  while (i < raw.length) {
    const ch = raw[i]
    if ((ch === "_" || ch === "^") && i + 1 < raw.length) {
      const script = ch === "_" ? "sub" : "sup"
      flushPlain()
      if (raw[i + 1] === "{") {
        const close = raw.indexOf("}", i + 2)
        if (close > i + 2) {
          runs.push({ text: raw.slice(i + 2, close), script })
          i = close + 1
          continue
        }
      }
      const next = raw[i + 1]
      if (/[A-Za-z0-9*+-]/.test(next)) {
        runs.push({ text: next, script })
        i += 2
        continue
      }
    }
    if (SUBSCRIPT_MAP[ch]) {
      flushPlain()
      runs.push({ text: SUBSCRIPT_MAP[ch], script: "sub" })
      i += 1
      continue
    }
    if (SUPERSCRIPT_MAP[ch]) {
      flushPlain()
      runs.push({ text: SUPERSCRIPT_MAP[ch], script: "sup" })
      i += 1
      continue
    }
    plain += ch
    i += 1
  }
  flushPlain()
  return runs.length > 0 ? runs : [{ text: raw }]
}

export function estimateTextWidthPx(text: string, fontSize = 11.5): number {
  let w = 0
  for (const ch of text) {
    if (/[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]/.test(ch)) {
      w += fontSize * 1.02
    } else if (ch === " ") {
      w += fontSize * 0.35
    } else {
      w += fontSize * (/[MW@%]/.test(ch) ? 1 : 0.66)
    }
  }
  return w
}

export function wrapFlowText(text: string, maxWidth: number, fontSize: number): string[] {
  const lines: string[] = []
  let line = ""
  let width = 0
  // Keep math modifiers together with the glyph they decorate.
  const groups = text.trim().match(/.(?:(?:[_^](?:\{[^}]+\}|[A-Za-z0-9*+-]))|[₀-₉ₗₖ⁰¹²³⁴⁵⁶⁷⁸⁹∗])*/gu) ?? []
  for (const group of groups) {
    const groupWidth = estimateTextWidthPx(group, fontSize)
    if (line && width + groupWidth > maxWidth) {
      lines.push(line)
      line = ""
      width = 0
    }
    line += group
    width += groupWidth
  }
  if (line) lines.push(line)
  return lines
}

export interface RectBox {
  x: number
  y: number
  w: number
  h: number
}

export interface PlacedAnnotation {
  anchorX: number
  anchorY: number
  box: RectBox
  textX: number
  textY: number
  needsLeader: boolean
}

function overlapArea(a: RectBox, b: RectBox, pad = 4): number {
  const ox = Math.min(a.x + a.w + pad, b.x + b.w + pad) - Math.max(a.x - pad, b.x - pad)
  const oy = Math.min(a.y + a.h + pad, b.y + b.h + pad) - Math.max(a.y - pad, b.y - pad)
  return ox > 0 && oy > 0 ? ox * oy : 0
}

/**
 * Place annotation pill boxes inside plot bounds while avoiding overlaps with markers
 * and previously placed labels.
 */
export function placeAnnotationsWithoutOverlap(
  items: readonly { x: number; y: number; label: string; marker: boolean }[],
  plotBounds: { left: number; right: number; top: number; bottom: number },
  obstacles: readonly RectBox[] = [],
): PlacedAnnotation[] {
  const placed: PlacedAnnotation[] = []
  const usedBoxes: RectBox[] = [...obstacles]
  const markers = items
    .filter((i) => i.marker)
    .map((i) => ({ x: i.x - 7, y: i.y - 7, w: 14, h: 14 }))

  for (const item of items) {
    const textW = estimateTextWidthPx(item.label, 11.5)
    const boxW = Math.min(plotBounds.right - plotBounds.left - 8, Math.ceil(textW + 14))
    const boxH = 22

    const candidates: Array<{ dx: number; dy: number; distPenalty: number }> = [
      { dx: 10, dy: -boxH - 6, distPenalty: 0 }, // top-right
      { dx: -boxW - 10, dy: -boxH - 6, distPenalty: 2 }, // top-left
      { dx: 10, dy: 8, distPenalty: 3 }, // bottom-right
      { dx: -boxW - 10, dy: 8, distPenalty: 4 }, // bottom-left
      { dx: -boxW / 2, dy: -boxH - 10, distPenalty: 5 }, // top-center
      { dx: -boxW / 2, dy: 12, distPenalty: 6 }, // bottom-center
      { dx: 14, dy: -boxH / 2, distPenalty: 8 }, // middle-right
      { dx: -boxW - 14, dy: -boxH / 2, distPenalty: 9 }, // middle-left
      { dx: 12, dy: -boxH - 26, distPenalty: 14 }, // far top-right
      { dx: -boxW - 12, dy: -boxH - 26, distPenalty: 15 }, // far top-left
      { dx: 12, dy: 26, distPenalty: 16 }, // far bottom-right
      { dx: -boxW - 12, dy: 26, distPenalty: 17 }, // far bottom-left
    ]

    let bestBox: RectBox = {
      x: Math.max(plotBounds.left + 4, Math.min(plotBounds.right - boxW - 4, item.x + 10)),
      y: Math.max(plotBounds.top + 4, Math.min(plotBounds.bottom - boxH - 4, item.y - boxH - 6)),
      w: boxW,
      h: boxH,
    }
    let bestScore = Number.POSITIVE_INFINITY

    for (const cand of candidates) {
      const rawX = item.x + cand.dx
      const rawY = item.y + cand.dy
      const clampedX = Math.max(
        plotBounds.left + 4,
        Math.min(plotBounds.right - boxW - 4, rawX),
      )
      const clampedY = Math.max(
        plotBounds.top + 4,
        Math.min(plotBounds.bottom - boxH - 4, rawY),
      )
      const box: RectBox = { x: clampedX, y: clampedY, w: boxW, h: boxH }

      let score = cand.distPenalty
      // Penalize clamping shift so natural placements win over edge-squished ones.
      score += (Math.abs(clampedX - rawX) + Math.abs(clampedY - rawY)) * 0.4
      for (const prev of usedBoxes) {
        score += overlapArea(box, prev, 4) * 5
      }
      for (const m of markers) {
        score += overlapArea(box, m, 2) * 3
      }
      if (score < bestScore) {
        bestScore = score
        bestBox = box
      }
    }

    usedBoxes.push(bestBox)
    const cx = bestBox.x + bestBox.w / 2
    const cy = bestBox.y + bestBox.h / 2
    const dist = Math.hypot(cx - item.x, cy - item.y)
    placed.push({
      anchorX: item.x,
      anchorY: item.y,
      box: bestBox,
      textX: bestBox.x + 7,
      textY: bestBox.y + 15,
      needsLeader: item.marker && dist > Math.max(boxW * 0.55, 26),
    })
  }

  return placed
}
