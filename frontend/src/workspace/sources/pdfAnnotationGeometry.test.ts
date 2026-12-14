import { describe, expect, it } from "vitest"
import {
  computeAspectBox,
  constrainLineEndpoint,
  hitTestItem,
} from "./PdfAnnotationLayer"
import type {
  EllipseAnnotation,
  LineAnnotation,
  StrokeAnnotation,
} from "./sourcesApi"

describe("PdfAnnotationLayer geometry and eraser hit-testing", () => {
  it("snaps near-horizontal straight highlighter within ±6° while keeping intentional diagonal free", () => {
    const snapped = constrainLineEndpoint([0.1, 0.5], [0.7, 0.52], 0.707, {
      gentleHorizontalSnap: true,
    })
    expect(snapped[0]).toBeCloseTo(0.7, 3)
    expect(snapped[1]).toBeCloseTo(0.5, 4)

    const diagonal = constrainLineEndpoint([0.1, 0.5], [0.5, 0.75], 0.707, {
      gentleHorizontalSnap: true,
    })
    expect(diagonal[1]).toBeCloseTo(0.75, 3)
  })

  it("compensates portrait page aspect ratio for Shift-locked visual circle/square", () => {
    // A4 portrait aspect ratio ≈ 0.707 (width / height)
    const aspect = 0.707
    const box = computeAspectBox([0.3, 0.3], [0.5, 0.4], aspect, true)
    // Visual width = box.w * aspect, visual height = box.h -> must match
    expect(box.w * aspect).toBeCloseTo(box.h, 3)
  })

  it("hits midpoints of solid/dashed lines and straight highlighters, plus ellipse border only", () => {
    const line: LineAnnotation = {
      id: "l1",
      type: "line",
      color: "#dc2626",
      width: 4,
      x1: 0.1,
      y1: 0.2,
      x2: 0.8,
      y2: 0.2,
      dashed: true,
    }
    expect(hitTestItem(line, 0.45, 0.205)).toBe(true)
    expect(hitTestItem(line, 0.45, 0.35)).toBe(false)

    const straightHi: StrokeAnnotation = {
      id: "h1",
      type: "highlighter",
      color: "#facc15",
      width: 18,
      opacity: 0.36,
      straight: true,
      points: [
        [0.15, 0.6],
        [0.85, 0.6],
      ],
    }
    expect(hitTestItem(straightHi, 0.5, 0.61)).toBe(true)
    expect(hitTestItem(straightHi, 0.5, 0.75)).toBe(false)

    const ellipse: EllipseAnnotation = {
      id: "e1",
      type: "ellipse",
      color: "#2563eb",
      width: 4,
      cx: 0.5,
      cy: 0.5,
      rx: 0.2,
      ry: 0.15,
    }
    // Right on top perimeter (0.5, 0.35)
    expect(hitTestItem(ellipse, 0.5, 0.35)).toBe(true)
    // Empty center of large circle should NOT be accidentally erased
    expect(hitTestItem(ellipse, 0.5, 0.5)).toBe(false)
  })
})
