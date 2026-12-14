import { describe, expect, test } from "vitest"
import expressions from "../../../../../backend/tests/fixtures/batch_c_expressions.json"
import reply from "../../../../../backend/tests/fixtures/batch_c_reply.json"
import { parseAnswerContentV3 } from "./parseRichReply"
import { evaluateSafeExpr } from "./safeExpr"
import { deriveShortCurveLabel, placeCurveShortLabels, tokenizeSvgMathText } from "./svgLayout"

describe("interactive math shared with backend", () => {
  const cases = expressions as [string, Record<string, number>, number | null][]
  test.each(cases)("%s", (expression, env, expected) => {
    expect(evaluateSafeExpr(expression, env)).toBe(expected)
  })
  test("non-finite inputs cannot be masked by later calculations", () => {
    expect(evaluateSafeExpr("x == 0", { x: NaN })).toBeNull()
    expect(evaluateSafeExpr("1/x", { x: Infinity })).toBeNull()
  })
})

test("coordinate labels preserve Songti, upright KaTeX and italic variables", () => {
  const runs = tokenizeSvgMathText("平均可变成本 AVC：P_{1}=20")
  expect(runs).toEqual(expect.arrayContaining([
    expect.objectContaining({ text: "平均可变成本 ", fontKind: "cjk" }),
    expect.objectContaining({ text: "AVC", fontKind: "math_roman" }),
    expect.objectContaining({ text: "P", fontKind: "math_var" }),
    expect.objectContaining({ text: "1", script: "sub", fontKind: "math_roman" }),
    expect.objectContaining({ text: "=20", fontKind: "math_roman" }),
  ]))
  expect(deriveShortCurveLabel("平均可变成本（AVC）")).toBe("AVC")
  expect(deriveShortCurveLabel("短期边际成本 SMC")).toBe("SMC")
  expect(deriveShortCurveLabel("Average Variable Cost (AVC)")).toBe("AVC")
  expect(deriveShortCurveLabel("边际成本", "MC")).toBe("MC")
})

test("direct curve labels avoid occupied boxes and fit inside the plot", () => {
  const bounds = { left: 5, right: 200, top: 5, bottom: 100 }
  const obstacle = { x: 142, y: 48, w: 52, h: 24 }
  const points = [{ x: 35, y: 56 }, { x: 147, y: 56 }]
  const placed = placeCurveShortLabels([
    { curveIndex: 0, label: "AVC", points },
    { curveIndex: 1, label: "SMC", points },
  ], bounds, [obstacle])
  expect(placed.map((entry) => entry.label)).toEqual(["AVC", "SMC"])
  for (const { box } of placed) {
    expect(box.x).toBeGreaterThanOrEqual(bounds.left)
    expect(box.y).toBeGreaterThanOrEqual(bounds.top)
    expect(box.x + box.w).toBeLessThanOrEqual(bounds.right)
    expect(box.y + box.h).toBeLessThanOrEqual(bounds.bottom)
  }
  const [a, b] = placed.map((entry) => entry.box)
  const overlaps = (first: typeof obstacle, second: typeof obstacle) =>
    first.x < second.x + second.w && second.x < first.x + first.w &&
    first.y < second.y + second.h && second.y < first.y + first.h
  expect(overlaps(a, b)).toBe(false)
  expect(placed.some(({ box }) => overlaps(box, obstacle))).toBe(false)
})

const parse = (blocks: unknown[]) =>
  parseAnswerContentV3({ schema_version: 3, provider: "responses", mode: "sources_only", blocks, citations: [] }, [])

test("all ordered Batch C blocks are parsed without affecting earlier v3 kinds", () => {
  expect(parse(reply.blocks)?.blocks.map(({ kind }) => kind)).toEqual(reply.blocks.map(({ kind }) => kind))
})

test.each([
  ["interactive_lab", "controls"], ["data_table", "rows"], ["glossary", "terms"],
  ["flashcards", "cards"], ["quiz_set", "questions"],
])("%s locally degrades when its primary payload is invalid", (kind, field) => {
  const original = reply.blocks.find((block) => block.kind === kind)
  const parsed = parse([reply.blocks[0], { ...original, [field]: [] }, reply.blocks[3]])
  expect(parsed?.blocks.map((block) => block.kind)).toEqual(["markdown", "degraded", "diagram"])
  expect(parsed?.blocks[1]).toMatchObject({ originalKind: kind })
})
