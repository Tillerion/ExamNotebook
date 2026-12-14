/**
 * Local, zero-WASM, zero-CDN Shiki highlighter powered by Shiki's JS RegExp engine.
 * Absorbs on-demand 26-language / 10-theme loading + bounded LRU cache from
 * Tillerion/obsidian-code-palette (MIT) while keeping ExamNotebook's strict `script-src 'self'` CSP.
 */
import { createHighlighterCore, type HighlighterCore } from "shiki/core"
import { createJavaScriptRegexEngine } from "shiki/engine/javascript"
import {
  findCodeLanguageSpec,
  findCodeThemeSpec,
  type CodeThemeSpec,
} from "./codePaletteCatalog"

export interface ShikiTokenSpan {
  content: string
  color?: string
  fontStyle?: number
}

export interface ShikiHighlightResult {
  lines: ShikiTokenSpan[][]
  fg?: string
  bg?: string
  themeId: string
  themeDark: boolean
}

export function resolveShikiLanguage(raw?: string): { shikiLang: string | null; label: string } {
  const cleaned = (raw ?? "").trim().toLowerCase()
  if (!cleaned) return { shikiLang: null, label: "代码" }
  const spec = findCodeLanguageSpec(cleaned)
  if (spec) return { shikiLang: spec.id, label: spec.name }
  return { shikiLang: null, label: cleaned.toUpperCase() }
}

const MAX_CACHE_ENTRIES = 256
const MAX_CACHE_CHARS = 2_000_000

const tokenCache = new Map<string, { result: ShikiHighlightResult; size: number }>()
let tokenCacheChars = 0

function makeCacheKey(code: string, lang: string, themeId: string): string {
  return `${themeId}\0${lang}\0${code}`
}

export function getCachedShikiResult(
  code: string,
  lang: string,
  themeId: string,
): ShikiHighlightResult | null {
  const key = makeCacheKey(code, lang, themeId)
  const hit = tokenCache.get(key)
  if (!hit) return null
  // Refresh LRU order
  tokenCache.delete(key)
  tokenCache.set(key, hit)
  return hit.result
}

function storeCachedResult(key: string, result: ShikiHighlightResult, size: number): void {
  if (size > 200_000) return
  const existing = tokenCache.get(key)
  if (existing) {
    tokenCacheChars -= existing.size
    tokenCache.delete(key)
  }
  tokenCache.set(key, { result, size })
  tokenCacheChars += size
  while (tokenCache.size > MAX_CACHE_ENTRIES || tokenCacheChars > MAX_CACHE_CHARS) {
    const oldestKey = tokenCache.keys().next().value
    if (oldestKey === undefined) break
    const oldest = tokenCache.get(oldestKey)
    if (oldest) tokenCacheChars -= oldest.size
    tokenCache.delete(oldestKey)
  }
}

let highlighterPromise: Promise<HighlighterCore> | null = null
const loadedThemes = new Set<string>()
const loadingThemes = new Map<string, Promise<void>>()
const loadedLangs = new Set<string>()
const loadingLangs = new Map<string, Promise<void>>()
const themeMetaCache = new Map<string, { fg?: string; bg?: string; dark: boolean }>()

export function getLocalShikiHighlighter(): Promise<HighlighterCore> {
  if (!highlighterPromise) {
    highlighterPromise = createHighlighterCore({
      themes: [
        import("@shikijs/themes/github-light"),
        import("@shikijs/themes/github-dark"),
      ],
      langs: [
        import("@shikijs/langs/python"),
        import("@shikijs/langs/javascript"),
        import("@shikijs/langs/typescript"),
        import("@shikijs/langs/sql"),
      ],
      engine: createJavaScriptRegexEngine(),
    }).then((hl) => {
      loadedThemes.add("github-light")
      loadedThemes.add("github-dark")
      loadedLangs.add("python")
      loadedLangs.add("javascript")
      loadedLangs.add("typescript")
      loadedLangs.add("sql")
      return hl
    })
  }
  return highlighterPromise
}

async function ensureThemeLoaded(hl: HighlighterCore, themeId: string): Promise<CodeThemeSpec> {
  const spec = findCodeThemeSpec(themeId) ?? findCodeThemeSpec("github-light")!
  if (loadedThemes.has(spec.id)) return spec
  let inflight = loadingThemes.get(spec.id)
  if (!inflight) {
    inflight = spec
      .load()
      .then((mod) => hl.loadTheme(mod.default))
      .then(() => {
        loadedThemes.add(spec.id)
      })
      .finally(() => {
        loadingThemes.delete(spec.id)
      })
    loadingThemes.set(spec.id, inflight)
  }
  await inflight
  return spec
}

async function ensureLanguageLoaded(hl: HighlighterCore, langId: string): Promise<string | null> {
  const spec = findCodeLanguageSpec(langId)
  if (!spec) return null
  if (loadedLangs.has(spec.id)) return spec.id
  let inflight = loadingLangs.get(spec.id)
  if (!inflight) {
    inflight = spec
      .load()
      .then((mod) => hl.loadLanguage(mod.default))
      .then(() => {
        loadedLangs.add(spec.id)
      })
      .finally(() => {
        loadingLangs.delete(spec.id)
      })
    loadingLangs.set(spec.id, inflight)
  }
  await inflight
  return spec.id
}

export async function getShikiThemeColors(
  themeId: string,
): Promise<{ fg?: string; bg?: string; dark: boolean }> {
  const cached = themeMetaCache.get(themeId)
  if (cached) return cached
  const hl = await getLocalShikiHighlighter()
  const spec = await ensureThemeLoaded(hl, themeId)
  const themeObj = hl.getTheme(spec.id)
  const meta = { fg: themeObj.fg, bg: themeObj.bg, dark: spec.dark }
  themeMetaCache.set(spec.id, meta)
  return meta
}

export async function highlightCodeWithPalette(
  code: string,
  lang: string | null,
  themeId: string,
): Promise<ShikiHighlightResult> {
  const effectiveLangKey = lang ? (findCodeLanguageSpec(lang)?.id ?? "text") : "text"
  const resolvedThemeId = findCodeThemeSpec(themeId)?.id ?? "github-light"
  const cacheKey = makeCacheKey(code, effectiveLangKey, resolvedThemeId)
  const cached = tokenCache.get(cacheKey)
  if (cached) {
    tokenCache.delete(cacheKey)
    tokenCache.set(cacheKey, cached)
    return cached.result
  }

  const hl = await getLocalShikiHighlighter()
  const themeSpec = await ensureThemeLoaded(hl, resolvedThemeId)
  const themeObj = hl.getTheme(themeSpec.id)
  themeMetaCache.set(themeSpec.id, { fg: themeObj.fg, bg: themeObj.bg, dark: themeSpec.dark })

  const loadedLang = effectiveLangKey !== "text" ? await ensureLanguageLoaded(hl, effectiveLangKey) : null
  if (!loadedLang) {
    const plainLines: ShikiTokenSpan[][] = code.split("\n").map((line) => [
      { content: line, color: themeObj.fg },
    ])
    const res: ShikiHighlightResult = {
      lines: plainLines,
      fg: themeObj.fg,
      bg: themeObj.bg,
      themeId: themeSpec.id,
      themeDark: themeSpec.dark,
    }
    storeCachedResult(cacheKey, res, code.length)
    return res
  }

  const { tokens, fg, bg } = hl.codeToTokens(code, {
    lang: loadedLang,
    theme: themeSpec.id,
  })
  const result: ShikiHighlightResult = {
    lines: tokens.map((line) =>
      line.map((t) => ({
        content: t.content,
        color: t.color,
        fontStyle: t.fontStyle,
      })),
    ),
    fg: fg ?? themeObj.fg,
    bg: bg ?? themeObj.bg,
    themeId: themeSpec.id,
    themeDark: themeSpec.dark,
  }
  storeCachedResult(cacheKey, result, code.length)
  return result
}

/** Backward-compatible helper used by existing callers and tests. */
export async function highlightCodeLinesWithShiki(
  code: string,
  shikiLang: string,
  isDark: boolean,
  themeId?: string,
): Promise<ShikiTokenSpan[][]> {
  const effectiveTheme = themeId ?? (isDark ? "github-dark" : "github-light")
  const res = await highlightCodeWithPalette(code, shikiLang, effectiveTheme)
  return res.lines
}
