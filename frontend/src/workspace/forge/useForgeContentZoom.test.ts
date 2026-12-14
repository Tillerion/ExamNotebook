import { describe, expect, test } from "vitest"
import {
  clampForgeZoom,
  FORGE_ZOOM_MAX,
  FORGE_ZOOM_MIN,
  FORGE_ZOOM_STEP,
} from "./useForgeContentZoom"

describe("useForgeContentZoom helpers", () => {
  test("clamps zoom scale cleanly within [0.6, 2.2] and handles non-finite inputs", () => {
    expect(FORGE_ZOOM_MIN).toBe(0.6)
    expect(FORGE_ZOOM_MAX).toBe(2.2)
    expect(FORGE_ZOOM_STEP).toBe(0.1)

    expect(clampForgeZoom(0.1)).toBe(FORGE_ZOOM_MIN)
    expect(clampForgeZoom(0.6)).toBe(0.6)
    expect(clampForgeZoom(1)).toBe(1)
    expect(clampForgeZoom(1.234)).toBe(1.23)
    expect(clampForgeZoom(2.2)).toBe(2.2)
    expect(clampForgeZoom(5.0)).toBe(FORGE_ZOOM_MAX)
    expect(clampForgeZoom(Number.NaN)).toBe(1)
    expect(clampForgeZoom(Number.POSITIVE_INFINITY)).toBe(1)
  })
})
