// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest"
import {
  FONT_DEFAULTS,
  FONT_PRESETS,
  detectLocalFontAvailable,
  getFontPreferenceCssVars,
  matchFontPreset,
  normalizeFontPreferences,
  resetLocalFontProbeCache,
} from "./fontCatalog"
import { DEFAULT_PREFERENCES, sanitizePreferences } from "../preferences"

afterEach(() => {
  resetLocalFontProbeCache()
})

describe("fontCatalog whitelist, presets, and optical calibration", () => {
  it("normalizes missing, unknown, and CSS-injection values safely back to defaults", () => {
    expect(normalizeFontPreferences(undefined)).toEqual(FONT_DEFAULTS)
    expect(
      normalizeFontPreferences({
        readingZhFont: 'wenyuan-serif"; background: url(https://evil.test/x)',
        readingLatinFont: "outfit; } body { color: red }",
        uiZhFont: "../etc/passwd",
        uiLatinFont: "Comic Sans MS",
      }),
    ).toEqual(FONT_DEFAULTS)

    const sanitized = sanitizePreferences({
      ...DEFAULT_PREFERENCES,
      readingZhFont: "evil; font-size: 999px",
      readingLatinFont: "unknown",
      uiZhFont: "system-simsun", // serif not allowed in UI zone
      uiLatinFont: "serif-classic", // not allowed in UI zone
    })
    expect(sanitized.readingZhFont).toBe("wenyuan-serif")
    expect(sanitized.readingLatinFont).toBe("serif-classic")
    expect(sanitized.uiZhFont).toBe("wenyuan-sans")
    expect(sanitized.uiLatinFont).toBe("google-sans")
  })

  it("matches all four built-in presets and reports custom when diverging", () => {
    for (const preset of FONT_PRESETS) {
      expect(matchFontPreset(preset.selection)).toBe(preset.id)
    }
    expect(
      matchFontPreset({
        ...FONT_DEFAULTS,
        readingLatinFont: "outfit",
      }),
    ).toBe("custom")
  })

  it("emits calibrated CSS variables per font family (WenYuan, KaiTi +6%, SimSun auto synthesis, tabular mono)", () => {
    const academic = getFontPreferenceCssVars(FONT_DEFAULTS)
    expect(academic["--sn-font-serif"]).toContain("SNBookLatin")
    expect(academic["--sn-font-serif"]).toContain("SNWenYuanSerifSC")
    expect(academic["--sn-font-book-serif"]).toBe(academic["--sn-font-serif"])
    expect(academic["--sn-font-sans"]).toContain("Google Sans Text")
    expect(academic["--sn-font-sans"]).toContain("SNWenYuanSansSC")
    expect(academic["--sn-reading-font-synthesis"]).toBe("none")
    expect(academic["--sn-reading-font-scale"]).toBe("1")
    expect(academic["--sn-katex-scale"]).toBe("1.07")

    const kaiti = getFontPreferenceCssVars({
      ...FONT_DEFAULTS,
      readingZhFont: "system-kaiti",
      readingLatinFont: "mono-tabular",
    })
    expect(kaiti["--sn-font-serif"]).toContain("SNMonoLatin")
    expect(kaiti["--sn-font-serif"]).toContain("KaiTi")
    expect(kaiti["--sn-reading-font-synthesis"]).toBe("auto")
    expect(kaiti["--sn-reading-font-scale"]).toBe("1.06")
    expect(kaiti["--sn-katex-scale"]).toBe("1.02")
    expect(kaiti["--sn-reading-font-numeric"]).toBe("tabular-nums")

    const simsun = getFontPreferenceCssVars({
      ...FONT_DEFAULTS,
      readingZhFont: "system-simsun",
    })
    expect(simsun["--sn-reading-font-synthesis"]).toBe("auto")
    expect(simsun["--sn-reading-font-scale"]).toBe("1")
    expect(simsun["--sn-katex-scale"]).toBe("1.05")

    const harmony = getFontPreferenceCssVars({
      ...FONT_DEFAULTS,
      readingZhFont: "harmonyos-sans",
      uiZhFont: "harmonyos-sans",
      uiLatinFont: "outfit",
    })
    expect(harmony["--sn-font-serif"]).toContain('"HarmonyOS Sans SC", "SNWenYuanSansSC"')
    expect(harmony["--sn-font-sans"]).toContain('"Outfit"')
    expect(harmony["--sn-font-sans"]).toContain('"HarmonyOS Sans SC", "SNWenYuanSansSC"')
    expect(harmony["--sn-reading-font-synthesis"]).toBe("none")
  })

  it("degrades safely without throwing when probing local fonts in jsdom", () => {
    expect(detectLocalFontAvailable("__NonExistentExamNotebookFont__")).toBe(false)
    expect(detectLocalFontAvailable('bad"font;name')).toBe(false)
    expect(typeof detectLocalFontAvailable("HarmonyOS Sans SC")).toBe("boolean")
  })
})
