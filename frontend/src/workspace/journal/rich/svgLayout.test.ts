import { describe, expect, test } from "vitest"
import {
  buildMonotoneCubicPath,
  computeNiceAxis,
  formatNiceTick,
  parseMathTextRuns,
  placeAnnotationsWithoutOverlap,
  wrapFlowText,
} from "./svgLayout"

describe("SVG diagram geometry", () => {
  test("rounds bounds outwards with consistent ticks and distinguishes small decimals", () => {
    expect(computeNiceAxis(-1.6, 8.2, 6)).toEqual({
      min: -2, max: 10, step: 2, ticks: [-2, 0, 2, 4, 6, 8, 10],
    })
    const { ticks } = computeNiceAxis(-0.0006, 0.0007)
    expect(new Set(ticks.map(formatNiceTick)).size).toBe(ticks.length)
    expect(formatNiceTick(-0)).toBe("0")
  })

  test("interpolates sample points and limits spline overshoot at a local maximum", () => {
    const path = buildMonotoneCubicPath([
      { x: 0, y: 0 }, { x: 12, y: 8 }, { x: 15, y: 7 }, { x: 40, y: 0 },
    ])
    const segments = path.split("C").slice(1)
    expect(segments).toHaveLength(3)
    const bounds = [[0, 8], [7, 8], [0, 7]]
    segments.forEach((segment, index) => {
      const [, firstY, , secondY, , endY] = segment.trim().split(/[ ,]/).map(Number)
      const [min, max] = bounds[index]
      for (const value of [firstY, secondY, endY]) {
        expect(value).toBeGreaterThanOrEqual(min)
        expect(value).toBeLessThanOrEqual(max)
      }
    })
  })

  test("keeps vertical and horizontal references linear", () => {
    expect(buildMonotoneCubicPath([{ x: 4, y: 1 }, { x: 4, y: 9 }]))
      .toBe("M4.0,1.0 L4.0,9.0")
    expect(buildMonotoneCubicPath([{ x: 0, y: 1 }, { x: 3, y: 1 }, { x: 6, y: 1 }]))
      .not.toContain("C")
  })

  test("parses math modifiers and wraps full flow text without splitting modifiers", () => {
    expect(parseMathTextRuns("AP_L / MP₁ / Q^*")).toEqual([
      { text: "AP" }, { text: "L", script: "sub" }, { text: " / MP" },
      { text: "1", script: "sub" }, { text: " / Q" }, { text: "*", script: "sup" },
    ])
    const text = "根据 AP_L 与 MP_L 曲线相交的位置判断生产阶段"
    const lines = wrapFlowText(text, 48, 13)
    expect(lines.length).toBeGreaterThan(2)
    expect(lines.join("")).toBe(text)
    expect(lines.every((line) => !line.startsWith("_"))).toBe(true)
  })

  test("separates nearby labels and avoids occupied space inside plot bounds", () => {
    const bounds = { left: 0, right: 280, top: 0, bottom: 150 }
    const obstacle = { x: 132, y: 42, w: 58, h: 26 }
    const items = [
      { x: 122, y: 75, label: "AP_L = MP_L", marker: true },
      { x: 126, y: 77, label: "交点 A", marker: true },
      { x: 276, y: 146, label: "Q^*", marker: true },
    ]
    const boxes = placeAnnotationsWithoutOverlap(items, bounds, [obstacle]).map((item) => item.box)
    boxes.forEach((a, index) => {
      expect(a.x).toBeGreaterThanOrEqual(bounds.left)
      expect(a.y).toBeGreaterThanOrEqual(bounds.top)
      expect(a.x + a.w).toBeLessThanOrEqual(bounds.right)
      expect(a.y + a.h).toBeLessThanOrEqual(bounds.bottom)
      for (const b of [obstacle, ...boxes.slice(index + 1)]) {
        expect(a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h)
          .toBe(false)
      }
    })
  })
})
