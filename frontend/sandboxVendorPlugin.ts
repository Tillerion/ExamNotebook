import { readFileSync } from "node:fs"
import { createRequire } from "node:module"
import { dirname, resolve } from "node:path"
import { rolldown } from "rolldown"
import type { Plugin } from "vite"

const VIRTUAL_KATEX = "virtual:study-sandbox-katex"
const VIRTUAL_ECHARTS = "virtual:study-sandbox-echarts"
const VIRTUAL_THREE = "virtual:study-sandbox-three"

const RESOLVED_PREFIX = "\0"

function buildInlinedKatexBundle(katexDistDir: string): { css: string; js: string } {
  const rawCss = readFileSync(resolve(katexDistDir, "katex.min.css"), "utf8")
  const js = readFileSync(resolve(katexDistDir, "katex.min.js"), "utf8")
  const fontCache = new Map<string, string>()

  const getFontDataUrl = (filename: string): string => {
    const existing = fontCache.get(filename)
    if (existing) return existing
    const b64 = readFileSync(resolve(katexDistDir, "fonts", filename)).toString("base64")
    const dataUrl = `data:font/woff2;base64,${b64}`
    fontCache.set(filename, dataUrl)
    return dataUrl
  }

  // Replace multi-format src lists with inline woff2 data URIs for zero-CDN CSP font-src data:
  const css = rawCss.replace(
    /url\(fonts\/([A-Za-z0-9_-]+\.woff2)\)\s*format\("woff2"\)(?:,url\(fonts\/[^)]+\)\s*format\("[^"]+"\))*/g,
    (_match, woff2File: string) => `url("${getFontDataUrl(woff2File)}") format("woff2")`,
  )

  return { css, js }
}

async function buildThreeIifeBundle(): Promise<string> {
  const ENTRY_ID = "virtual:study-three-entry"
  const bundle = await rolldown({
    input: ENTRY_ID,
    plugins: [
      {
        name: "study-three-entry",
        resolveId(id) {
          if (id === ENTRY_ID) return id
        },
        load(id) {
          if (id !== ENTRY_ID) return null
          return [
            'import * as THREE_NS from "three";',
            'import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";',
            "const THREE = Object.assign({}, THREE_NS, { OrbitControls });",
            'if (typeof window !== "undefined") { window.THREE = THREE; }',
          ].join("\n")
        },
      },
    ],
  })
  try {
    const out = await bundle.generate({
      format: "iife",
      name: "__STUDY_THREE__",
      minify: true,
    })
    return out.output[0]?.code ?? ""
  } finally {
    await bundle.close()
  }
}

export function sandboxVendorPlugin(): Plugin {
  const require = createRequire(import.meta.url)
  let cachedKatex: string | null = null
  let cachedEcharts: string | null = null
  let cachedThreePromise: Promise<string> | null = null

  return {
    name: "examnotebook-sandbox-vendor",
    resolveId(id) {
      if (id === VIRTUAL_KATEX || id === VIRTUAL_ECHARTS || id === VIRTUAL_THREE) {
        return RESOLVED_PREFIX + id
      }
    },
    async load(id) {
      if (id === RESOLVED_PREFIX + VIRTUAL_KATEX) {
        if (!cachedKatex) {
          const katexDir = dirname(require.resolve("katex/package.json"))
          const { css, js } = buildInlinedKatexBundle(resolve(katexDir, "dist"))
          cachedKatex = `export const katexCss = ${JSON.stringify(css)};\nexport const katexJs = ${JSON.stringify(js)};\n`
        }
        return cachedKatex
      }
      if (id === RESOLVED_PREFIX + VIRTUAL_ECHARTS) {
        if (!cachedEcharts) {
          const echartsDir = dirname(require.resolve("echarts/package.json"))
          const js = readFileSync(resolve(echartsDir, "dist", "echarts.min.js"), "utf8")
          cachedEcharts = `export const echartsJs = ${JSON.stringify(js)};\n`
        }
        return cachedEcharts
      }
      if (id === RESOLVED_PREFIX + VIRTUAL_THREE) {
        if (!cachedThreePromise) {
          cachedThreePromise = buildThreeIifeBundle().then(
            (js) => `export const threeJs = ${JSON.stringify(js)};\n`,
          )
        }
        return cachedThreePromise
      }
    },
  }
}
