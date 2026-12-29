// @vitest-environment jsdom
import { afterEach, describe, expect, it } from "vitest"
import {
  FONT_DEFAULTS,
  FONT_PRESETS,
  READING_LATIN_FONTS,
  READING_ZH_FONTS,
  UI_LATIN_FONTS,
  UI_ZH_FONTS,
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
    expect(
      academic["--sn-font-serif"].startsWith(
        '"SNTimesNative", "SNTimesCompat", "Times New Roman", Times, Georgia, "SNWenYuanSerifSC"',
      ),
    ).toBe(true)
    expect(academic["--sn-font-serif"]).not.toContain("SNBookLatin")
    expect(academic["--sn-font-serif"].indexOf('"SNTimesNative"')).toBeLessThan(
      academic["--sn-font-serif"].indexOf('"SNTimesCompat"'),
    )
    expect(academic["--sn-font-serif"].indexOf('"SNTimesCompat"')).toBeLessThan(
      academic["--sn-font-serif"].indexOf('"Times New Roman"'),
    )
    expect(academic["--sn-font-serif"].indexOf('"Times New Roman"')).toBeLessThan(
      academic["--sn-font-serif"].indexOf("SNWenYuanSerifSC"),
    )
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

  it("uses real font family names across all zone options and preset hints without abstract serif/sans jargon", () => {
    const forbidden = /衬线|无衬线|等宽|经典学术|几何|原生宋体|原生楷体/
    for (const entry of [
      ...READING_ZH_FONTS,
      ...READING_LATIN_FONTS,
      ...UI_ZH_FONTS,
      ...UI_LATIN_FONTS,
      ...FONT_PRESETS,
    ]) {
      expect(entry.label).not.toMatch(forbidden)
      expect(entry.hint).not.toMatch(forbidden)
    }

    expect(READING_LATIN_FONTS.map((o) => o.label)).toEqual([
      "Times New Roman",
      "Outfit",
      "Google Sans Text",
      "Segoe UI / SF Pro",
      "Cascadia Mono / Consolas",
    ])
    expect(UI_LATIN_FONTS.map((o) => o.label)).toEqual([
      "Google Sans Text",
      "Outfit",
      "Segoe UI / SF Pro",
    ])
    expect(READING_ZH_FONTS.map((o) => o.label)).toEqual([
      "文渊宋体",
      "文渊黑体",
      "文渊圆体",
      "鸿蒙黑体（本机）",
      "微软雅黑 / 苹方",
      "宋体",
      "楷体",
    ])
    expect(UI_ZH_FONTS.map((o) => o.label)).toEqual([
      "文渊黑体",
      "文渊圆体",
      "鸿蒙黑体（本机）",
      "微软雅黑 / 苹方",
    ])
    expect(FONT_PRESETS.find((p) => p.id === "academic")?.hint).toBe(
      "文渊宋体 + Times New Roman · 默认",
    )
    expect(FONT_PRESETS.find((p) => p.id === "classic-exam")?.hint).toBe(
      "宋体 + 微软雅黑",
    )
  })

  it("guards SNTimesNative and SNTimesCompat against Android fonts.xml alias interception and desktop scaling distortion", async () => {
    const load = (specifier: string) => import(/* @vite-ignore */ specifier)
    const { readFileSync } = (await load("node:fs")) as {
      readFileSync: (path: string, encoding: "utf8") => string
    }
    const { resolve } = (await load("node:path")) as {
      resolve: (...parts: string[]) => string
    }
    const { cwd } = (await load("node:process")) as { cwd: () => string }
    const base = resolve(cwd(), "src", "workspace")
    const latinCss = readFileSync(resolve(base, "fonts", "latin-fonts.css"), "utf8")
    const workspaceCss = readFileSync(resolve(base, "workspace.css"), "utf8")

    const serifVarMatch = workspaceCss.match(/--sn-font-serif:\s*([^;]+);/)
    expect(serifVarMatch).not.toBeNull()
    const serifVar = serifVarMatch![1]
    expect(serifVar.indexOf('"SNTimesNative"')).toBeGreaterThanOrEqual(0)
    expect(serifVar.indexOf('"SNTimesNative"')).toBeLessThan(serifVar.indexOf('"SNTimesCompat"'))
    expect(serifVar.indexOf('"SNTimesCompat"')).toBeLessThan(serifVar.indexOf('"Times New Roman"'))

    const blocks = [...latinCss.matchAll(/@font-face\s*\{([\s\S]*?)\}/g)].map((m) => m[1])
    const nativeBlocks = blocks.filter((b) => b.includes('font-family: "SNTimesNative"'))
    const compatBlocks = blocks.filter((b) => b.includes('font-family: "SNTimesCompat"'))
    expect(nativeBlocks).toHaveLength(4)
    expect(compatBlocks).toHaveLength(4)

    for (const psName of [
      "TimesNewRomanPSMT",
      "TimesNewRomanPS-BoldMT",
      "TimesNewRomanPS-ItalicMT",
      "TimesNewRomanPS-BoldItalicMT",
    ]) {
      expect(nativeBlocks.some((b) => b.includes(`local("${psName}")`))).toBe(true)
    }
    for (const b of nativeBlocks) {
      expect(b).not.toContain("url(")
      expect(b).not.toContain("size-adjust")
      expect(b).not.toContain('local("Times New Roman")')
    }

    for (const woff2 of [
      "/fonts/tex-gyre-termes/termes-400.woff2",
      "/fonts/tex-gyre-termes/termes-700.woff2",
      "/fonts/tex-gyre-termes/termes-400-italic.woff2",
      "/fonts/tex-gyre-termes/termes-700-italic.woff2",
    ]) {
      expect(compatBlocks.some((b) => b.includes(woff2) && b.includes("size-adjust:"))).toBe(true)
    }
    for (const b of compatBlocks) {
      expect(b).not.toContain("local(")
    }
    expect(latinCss).not.toContain('local("Times New Roman")')
    expect(latinCss).not.toContain("liberation-serif")
  })

  it("bundles 60 genuine wOF2 shards including native WenYuan Serif SC 500 Medium core+ext with 0 overlap", async () => {
    const load = (specifier: string) => import(/* @vite-ignore */ specifier)
    const { readFileSync, readdirSync } = (await load("node:fs")) as {
      readFileSync: (path: string, encoding?: "utf8") => string | Uint8Array
      readdirSync: (path: string, opts: { withFileTypes: true }) => Array<{ name: string; isDirectory: () => boolean }>
    }
    const { resolve } = (await load("node:path")) as {
      resolve: (...parts: string[]) => string
    }
    const { cwd } = (await load("node:process")) as { cwd: () => string }

    const fontsRoot = resolve(cwd(), "public", "fonts")
    const diskWoff2: string[] = []
    for (const dir of readdirSync(fontsRoot, { withFileTypes: true })) {
      if (!dir.isDirectory()) continue
      for (const file of readdirSync(resolve(fontsRoot, dir.name), { withFileTypes: true })) {
        if (file.name.endsWith(".woff2")) {
          const full = resolve(fontsRoot, dir.name, file.name)
          const buf = readFileSync(full) as Uint8Array
          expect(String.fromCharCode(buf[0], buf[1], buf[2], buf[3])).toBe("wOF2")
          diskWoff2.push(`/fonts/${dir.name}/${file.name}`)
        }
      }
    }
    expect(diskWoff2).toHaveLength(60)

    const fontsCssDir = resolve(cwd(), "src", "workspace", "fonts")
    const cssUrls = new Set<string>()
    for (const cssFile of ["latin-fonts.css", "wenyuan-serif.css", "wenyuan-sans.css", "wenyuan-rounded.css"]) {
      const text = readFileSync(resolve(fontsCssDir, cssFile), "utf8") as string
      for (const m of text.matchAll(/url\("(\/fonts\/[^"]+\.woff2)"\)/g)) {
        cssUrls.add(m[1])
      }
    }
    expect(new Set(diskWoff2)).toEqual(cssUrls)

    const serifCss = readFileSync(resolve(fontsCssDir, "wenyuan-serif.css"), "utf8") as string
    const serifBlocks = [...serifCss.matchAll(/@font-face\s*\{([\s\S]*?)\}/g)].map((m) => m[1])
    const w500Blocks = serifBlocks.filter((b) => b.includes("font-weight: 500;"))
    expect(w500Blocks).toHaveLength(9)
    expect(w500Blocks[0]).toContain("/fonts/wenyuan-serif-sc/wenyuan-serif-500-000-core.woff2")

    // Verify 0 unicode-range overlap across all 9 WenYuan Serif 500 shards
    const seen = new Set<number>()
    for (const block of w500Blocks) {
      const m = block.match(/unicode-range:\s*([^;]+);/)
      expect(m).not.toBeNull()
      for (const token of m![1].split(",")) {
        const clean = token.trim().replace(/^U\+/i, "")
        const [a, b] = clean.split("-")
        const start = parseInt(a, 16)
        const end = b ? parseInt(b, 16) : start
        for (let cp = start; cp <= end; cp++) {
          expect(seen.has(cp)).toBe(false)
          seen.add(cp)
        }
      }
    }
    expect(seen.size).toBe(13139)
  })

  it("resolves readingWeight per font capability and sanitizes invalid values safely", () => {
    // Missing readingWeight keeps legacy fallback (no override CSS var emitted)
    const unsetVars = getFontPreferenceCssVars(FONT_DEFAULTS)
    expect(unsetVars["--sn-reading-weight"]).toBeUndefined()
    expect(unsetVars["--sn-reading-weight-effective"]).toBeUndefined()

    // WenYuan Serif supports 400 and 500; 450 snaps to 500
    const serif500 = getFontPreferenceCssVars({ ...FONT_DEFAULTS, readingWeight: 500 })
    expect(serif500["--sn-reading-weight"]).toBe("500")
    expect(serif500["--sn-reading-weight-effective"]).toBe("500")

    const serif450 = getFontPreferenceCssVars({ ...FONT_DEFAULTS, readingWeight: 450 })
    expect(serif450["--sn-reading-weight"]).toBe("450")
    expect(serif450["--sn-reading-weight-effective"]).toBe("500")

    // Variable font WenYuan Sans supports exact 450
    const sans450 = getFontPreferenceCssVars({
      ...FONT_DEFAULTS,
      readingZhFont: "wenyuan-sans",
      readingWeight: 450,
    })
    expect(sans450["--sn-reading-weight-effective"]).toBe("450")

    // Single-weight SimSun clamps effective weight to 400 without dropping saved 500
    const simsun500 = getFontPreferenceCssVars({
      ...FONT_DEFAULTS,
      readingZhFont: "system-simsun",
      readingWeight: 500,
    })
    expect(simsun500["--sn-reading-weight"]).toBe("500")
    expect(simsun500["--sn-reading-weight-effective"]).toBe("400")

    // Invalid weights are dropped cleanly by sanitizePreferences
    const bad = sanitizePreferences({ ...DEFAULT_PREFERENCES, readingWeight: 600 })
    expect(bad.readingWeight).toBeUndefined()
    const badStr = sanitizePreferences({ ...DEFAULT_PREFERENCES, readingWeight: "500" })
    expect(badStr.readingWeight).toBeUndefined()
  })
})
