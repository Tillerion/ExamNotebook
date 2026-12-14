/**
 * Strict whitelist SVG sanitizer for rendering static inline SVG code blocks safely.
 * Blocks scripts, event handlers, foreignObject, external resources, and oversized input.
 * Safely flattens whitelisted visual rules from <style> blocks and inline style="..."
 * into direct presentation attributes so geometric/math SVGs never lose fill/stroke.
 */

export const MAX_SAFE_SVG_BYTES = 48 * 1024
export const MAX_SAFE_SVG_ELEMENTS = 350
export const MAX_SAFE_SVG_DIM = 2400

const ALLOWED_TAGS = new Set([
  "svg",
  "g",
  "path",
  "rect",
  "circle",
  "ellipse",
  "line",
  "polyline",
  "polygon",
  "text",
  "tspan",
  "defs",
  "marker",
  "lineargradient",
  "radialgradient",
  "stop",
  "clippath",
  "title",
  "desc",
])

const ALLOWED_ATTRS = new Set([
  "viewbox",
  "width",
  "height",
  "x",
  "y",
  "x1",
  "y1",
  "x2",
  "y2",
  "cx",
  "cy",
  "r",
  "rx",
  "ry",
  "d",
  "points",
  "fill",
  "fill-opacity",
  "fill-rule",
  "stroke",
  "stroke-width",
  "stroke-dasharray",
  "stroke-dashoffset",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-miterlimit",
  "stroke-opacity",
  "opacity",
  "transform",
  "text-anchor",
  "dominant-baseline",
  "alignment-baseline",
  "font-size",
  "font-weight",
  "font-style",
  "font-family",
  "letter-spacing",
  "vector-effect",
  "dx",
  "dy",
  "id",
  "marker-end",
  "marker-start",
  "marker-mid",
  "markerwidth",
  "markerheight",
  "markerunits",
  "refx",
  "refy",
  "orient",
  "offset",
  "stop-color",
  "stop-opacity",
  "clip-path",
  "gradientunits",
  "gradienttransform",
  "spreadmethod",
  "preserveaspectratio",
  "xmlns",
  "role",
  "aria-label",
])

const SAFE_CSS_VISUAL_PROPS = new Set([
  "fill",
  "fill-opacity",
  "fill-rule",
  "stroke",
  "stroke-width",
  "stroke-dasharray",
  "stroke-dashoffset",
  "stroke-linecap",
  "stroke-linejoin",
  "stroke-miterlimit",
  "stroke-opacity",
  "opacity",
  "font-size",
  "font-weight",
  "font-style",
  "font-family",
  "letter-spacing",
  "text-anchor",
  "dominant-baseline",
  "alignment-baseline",
  "vector-effect",
])

const UNSAFE_VALUE_RE =
  /(?:javascript\s*:|vbscript\s*:|data\s*:|https?\s*:|expression\s*\(|@import|behavior\s*:|\\00)/i
const URL_FUNC_RE = /url\s*\(\s*([^)]+)\)/gi
const LOCAL_REF_RE = /^['"]?#[a-zA-Z0-9_-]+['"]?$/
const SAFE_ID_RE = /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/

export type SafeSvgResult =
  | { ok: true; svg: string; width: number; height: number }
  | { ok: false; reason: string }

function parseNumericDimension(raw: string | null): number | null {
  if (!raw) return null
  const match = /^\s*(\d+(?:\.\d+)?)\s*(?:px)?\s*$/i.exec(raw)
  if (!match) return null
  const num = Number(match[1])
  if (!Number.isFinite(num) || num <= 0 || num > MAX_SAFE_SVG_DIM) return null
  return num
}

function parseViewBoxDimensions(raw: string | null): { w: number; h: number } | null {
  if (!raw) return null
  const parts = raw
    .trim()
    .split(/[\s,]+/)
    .map((p) => Number(p))
  if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return null
  const [, , w, h] = parts
  if (w <= 0 || h <= 0 || w > MAX_SAFE_SVG_DIM || h > MAX_SAFE_SVG_DIM) return null
  return { w, h }
}

function isSafeAttrValue(name: string, value: string): boolean {
  if (value.includes("\u0000") || value.length > 2000) return false
  if (name === "xmlns") {
    return value.trim() === "http://www.w3.org/2000/svg"
  }
  if (UNSAFE_VALUE_RE.test(value)) return false
  if (name === "id" && !SAFE_ID_RE.test(value.trim())) return false
  URL_FUNC_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = URL_FUNC_RE.exec(value)) !== null) {
    if (!LOCAL_REF_RE.test(match[1].trim())) {
      return false
    }
  }
  return true
}

interface ParsedCssDecl {
  value: string
  important: boolean
}

function parseSafeCssDeclarations(declText: string): Record<string, ParsedCssDecl> {
  const out: Record<string, ParsedCssDecl> = {}
  if (!declText) return out
  if (UNSAFE_VALUE_RE.test(declText)) {
    throw new Error("SVG 样式包含不安全的外部引用或表达式。")
  }
  for (const part of declText.split(";")) {
    const idx = part.indexOf(":")
    if (idx <= 0) continue
    const prop = part.slice(0, idx).trim().toLowerCase()
    const rawVal = part.slice(idx + 1).trim()
    const important = /!important\s*$/i.test(rawVal)
    const val = rawVal.replace(/!important\s*$/gi, "").trim()
    if (!prop || !val) continue
    if (!SAFE_CSS_VISUAL_PROPS.has(prop)) continue
    if (!isSafeAttrValue(prop, val)) {
      throw new Error(`SVG 样式属性 ${prop} 包含不安全的值。`)
    }
    const prev = out[prop]
    if (!prev || !prev.important || important) {
      out[prop] = { value: val, important }
    }
  }
  return out
}

interface ParsedCssRule {
  selector: string
  decls: Record<string, ParsedCssDecl>
}

function parseSafeStyleBlock(cssText: string): ParsedCssRule[] {
  const cleaned = cssText.replace(/\/\*[\s\S]*?\*\//g, "")
  if (/@import\b|expression\s*\(|javascript\s*:|https?\s*:/i.test(cleaned)) {
    throw new Error("SVG <style> 包含不允许的外部导入或脚本。")
  }
  const rules: ParsedCssRule[] = []
  const ruleRe = /([^{}@]+)\{([^{}]*)\}/g
  let m: RegExpExecArray | null
  while ((m = ruleRe.exec(cleaned)) !== null) {
    const selectors = m[1]
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
    const decls = parseSafeCssDeclarations(m[2])
    if (Object.keys(decls).length === 0) continue
    for (const sel of selectors) {
      // Only allow simple tag, .class, #id, or tag.class selectors
      if (/^[a-zA-Z0-9_.*#-]+$/.test(sel)) {
        rules.push({ selector: sel, decls })
      }
    }
  }
  return rules
}

function selectorSpecificity(selector: string): number {
  if (selector === "*") return 0
  if (selector.startsWith("#")) return 4
  if (selector.includes(".") && !selector.startsWith(".")) return 3
  if (selector.startsWith(".")) return 2
  return 1
}

function selectorMatchesElement(selector: string, tag: string, classList: Set<string>, id: string): boolean {
  if (selector === "*") return true
  if (selector.startsWith(".")) {
    return classList.has(selector.slice(1))
  }
  if (selector.startsWith("#")) {
    return id !== "" && id === selector.slice(1)
  }
  if (selector.includes(".")) {
    const [selTag, selClass] = selector.split(".", 2)
    return selTag.toLowerCase() === tag && classList.has(selClass)
  }
  return selector.toLowerCase() === tag
}

export function sanitizeStaticSvg(rawSvg: string): SafeSvgResult {
  const trimmed = rawSvg.trim()
  if (!trimmed) {
    return { ok: false, reason: "SVG 内容为空。" }
  }
  const byteLen = new TextEncoder().encode(trimmed).length
  if (byteLen > MAX_SAFE_SVG_BYTES) {
    return { ok: false, reason: "SVG 体积超过 48 KiB 安全上限。" }
  }
  if (/<!(?:doctype|entity)/i.test(trimmed)) {
    return { ok: false, reason: "SVG 不允许包含 DOCTYPE 或实体声明。" }
  }
  if (typeof DOMParser === "undefined") {
    return { ok: false, reason: "当前环境不支持安全 SVG 解析。" }
  }

  let doc: Document
  try {
    const parser = new DOMParser()
    doc = parser.parseFromString(trimmed, "image/svg+xml")
  } catch {
    return { ok: false, reason: "SVG 解析失败。" }
  }

  if (doc.getElementsByTagName("parsererror").length > 0) {
    return { ok: false, reason: "SVG 语法不完整，无法安全渲染。" }
  }

  const root = doc.documentElement
  if (!root || root.tagName.toLowerCase() !== "svg") {
    return { ok: false, reason: "根节点必须是 <svg>。" }
  }

  const vb = parseViewBoxDimensions(root.getAttribute("viewBox"))
  const attrW = parseNumericDimension(root.getAttribute("width"))
  const attrH = parseNumericDimension(root.getAttribute("height"))
  const width = vb?.w ?? attrW
  const height = vb?.h ?? attrH
  if (!width || !height) {
    return { ok: false, reason: "SVG 缺少有效的 viewBox 或安全尺寸声明。" }
  }

  let cssRules: ParsedCssRule[] = []
  try {
    const styleEls = Array.from(root.getElementsByTagName("style"))
    for (const sEl of styleEls) {
      cssRules = cssRules.concat(parseSafeStyleBlock(sEl.textContent ?? ""))
    }
  } catch (err) {
    return {
      ok: false,
      reason: err instanceof Error ? err.message : "SVG 样式未通过安全校验。",
    }
  }

  let elementCount = 0

  function sanitizeElement(sourceEl: Element, outDoc: Document): Element | null {
    const tag = sourceEl.tagName.toLowerCase()
    // Strip <style> elements after safely extracting their visual rules
    if (tag === "style") {
      return null
    }
    elementCount += 1
    if (elementCount > MAX_SAFE_SVG_ELEMENTS) {
      throw new Error("SVG 节点数量超过安全上限。")
    }
    if (!ALLOWED_TAGS.has(tag)) {
      throw new Error(`包含不允许的 SVG 元素 <${tag}>。`)
    }

    const cleanEl = outDoc.createElementNS("http://www.w3.org/2000/svg", sourceEl.tagName)
    const rawClass = sourceEl.getAttribute("class") ?? ""
    const classList = new Set(rawClass.split(/\s+/).filter(Boolean))
    const elemId = (sourceEl.getAttribute("id") ?? "").trim()

    // 1. Copy direct allowed presentation attributes FIRST (lowest priority per SVG/CSS spec)
    for (const attr of Array.from(sourceEl.attributes)) {
      const lowerName = attr.name.toLowerCase()
      if (lowerName.startsWith("on")) {
        throw new Error(`包含不允许的事件属性 ${attr.name}。`)
      }
      if (lowerName === "href" || lowerName === "xlink:href") {
        if (LOCAL_REF_RE.test(attr.value.trim())) {
          cleanEl.setAttribute(attr.name, attr.value.trim())
          continue
        }
        throw new Error(`包含不允许的外部引用属性 ${attr.name}。`)
      }
      if (lowerName === "style" || lowerName === "class") {
        continue
      }
      if (!ALLOWED_ATTRS.has(lowerName)) {
        continue
      }
      if (!isSafeAttrValue(lowerName, attr.value)) {
        throw new Error(`属性 ${attr.name} 包含不安全的值。`)
      }
      cleanEl.setAttribute(attr.name, attr.value)
    }

    // 2. Apply matched <style> rules and inline style="..." following CSS cascade (!important > inline > specificity > presentation)
    const matchedRules = cssRules
      .map((rule, idx) => ({ rule, idx, spec: selectorSpecificity(rule.selector) }))
      .filter(({ rule }) => selectorMatchesElement(rule.selector, tag, classList, elemId))
      .sort((a, b) => a.spec - b.spec || a.idx - b.idx)

    // 2a. Normal <style> declarations
    for (const { rule } of matchedRules) {
      for (const [prop, decl] of Object.entries(rule.decls)) {
        if (!decl.important && ALLOWED_ATTRS.has(prop)) {
          cleanEl.setAttribute(prop, decl.value)
        }
      }
    }

    // 2b. Normal inline style="..." declarations
    const inlineStyle = sourceEl.getAttribute("style")
    const parsedInline = inlineStyle ? parseSafeCssDeclarations(inlineStyle) : {}
    for (const [prop, decl] of Object.entries(parsedInline)) {
      if (!decl.important && ALLOWED_ATTRS.has(prop)) {
        cleanEl.setAttribute(prop, decl.value)
      }
    }

    // 2c. !important <style> declarations (override normal inline style per CSS cascade)
    for (const { rule } of matchedRules) {
      for (const [prop, decl] of Object.entries(rule.decls)) {
        if (decl.important && ALLOWED_ATTRS.has(prop)) {
          cleanEl.setAttribute(prop, decl.value)
        }
      }
    }

    // 2d. !important inline style="..." declarations (highest priority)
    for (const [prop, decl] of Object.entries(parsedInline)) {
      if (decl.important && ALLOWED_ATTRS.has(prop)) {
        cleanEl.setAttribute(prop, decl.value)
      }
    }

    // 4. Anti-black-blob safeguard: stroked wireframe paths/polylines/ellipses without explicit fill default to fill="none"
    const hasStroke =
      cleanEl.hasAttribute("stroke") &&
      (cleanEl.getAttribute("stroke") ?? "").trim().toLowerCase() !== "none"
    if (
      hasStroke &&
      !cleanEl.hasAttribute("fill") &&
      (tag === "path" || tag === "polyline" || tag === "ellipse" || tag === "polygon")
    ) {
      cleanEl.setAttribute("fill", "none")
    }

    for (const child of Array.from(sourceEl.childNodes)) {
      if (child.nodeType === 1) {
        const cleanChild = sanitizeElement(child as Element, outDoc)
        if (cleanChild) cleanEl.appendChild(cleanChild)
      } else if (child.nodeType === 3) {
        const text = child.textContent ?? ""
        if (text) {
          cleanEl.appendChild(outDoc.createTextNode(text))
        }
      }
    }
    return cleanEl
  }

  try {
    const outDoc = document.implementation.createDocument(
      "http://www.w3.org/2000/svg",
      "svg",
      null,
    )
    const cleanRoot = sanitizeElement(root, outDoc)
    if (!cleanRoot) {
      return { ok: false, reason: "SVG 清洗后为空。" }
    }
    if (!cleanRoot.getAttribute("viewBox")) {
      cleanRoot.setAttribute("viewBox", `0 0 ${width} ${height}`)
    }
    cleanRoot.setAttribute("xmlns", "http://www.w3.org/2000/svg")
    cleanRoot.removeAttribute("width")
    cleanRoot.removeAttribute("height")
    const serializer = new XMLSerializer()
    return {
      ok: true,
      svg: serializer.serializeToString(cleanRoot),
      width,
      height,
    }
  } catch (err) {
    return {
      ok: false,
      reason: err instanceof Error ? err.message : "SVG 未通过安全校验。",
    }
  }
}
