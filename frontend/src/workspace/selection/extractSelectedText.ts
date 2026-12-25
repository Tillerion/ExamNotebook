const BLOCK_TAG_NAMES = new Set([
  "ADDRESS",
  "ARTICLE",
  "ASIDE",
  "BLOCKQUOTE",
  "DD",
  "DIV",
  "DL",
  "DT",
  "FIGCAPTION",
  "FIGURE",
  "FOOTER",
  "H1",
  "H2",
  "H3",
  "H4",
  "H5",
  "H6",
  "HEADER",
  "HR",
  "LI",
  "MAIN",
  "NAV",
  "OL",
  "P",
  "PRE",
  "SECTION",
  "TABLE",
  "TR",
  "UL",
])

function readKatexAnnotation(root: ParentNode): string | null {
  const texNode =
    root.querySelector('annotation[encoding="application/x-tex"]') ??
    root.querySelector("annotation")
  const raw = texNode?.textContent?.trim()
  return raw ? raw : null
}

function normalizeExtractedWhitespace(raw: string): string {
  return raw
    .replace(/\r\n?/g, "\n")
    .replace(/\u00a0/g, " ")
    .split("\n")
    .map((line) => line.replace(/[ \t\f\v]+/g, " ").trim())
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim()
}

function getElementFromNode(node: Node | null): Element | null {
  if (!node) return null
  return node.nodeType === Node.ELEMENT_NODE ? (node as Element) : node.parentElement
}

function removeNonContentControls(fragment: DocumentFragment): void {
  const removable = fragment.querySelectorAll(
    "button, .sn-math-copy-btn, [data-no-selection-bar='true']",
  )
  removable.forEach((node) => node.remove())
}

function replaceKatexNodes(fragment: DocumentFragment, doc: Document): void {
  // 1. Block display formulas first so inner .katex is not double-wrapped.
  const displayNodes = Array.from(fragment.querySelectorAll(".katex-display"))
  for (const node of displayNodes) {
    if (!node.isConnected && !node.parentNode) continue
    const tex = readKatexAnnotation(node)
    if (tex) {
      node.replaceWith(doc.createTextNode(`\n$$\n${tex}\n$$\n`))
    } else {
      node.querySelectorAll(".katex-mathml").forEach((m) => m.remove())
    }
  }

  // 2. Inline formulas.
  const inlineNodes = Array.from(fragment.querySelectorAll(".katex"))
  for (const node of inlineNodes) {
    if (!node.parentNode) continue
    const tex = readKatexAnnotation(node)
    if (tex) {
      node.replaceWith(doc.createTextNode(`$${tex}$`))
    } else {
      node.querySelectorAll(".katex-mathml").forEach((m) => m.remove())
    }
  }

  // 3. Orphaned .katex-mathml (e.g. range started inside a .katex wrapper).
  const strayMathml = Array.from(fragment.querySelectorAll(".katex-mathml"))
  if (strayMathml.length > 0) {
    const hasHtmlLayer = Boolean(fragment.querySelector(".katex-html"))
    for (const mathml of strayMathml) {
      if (!mathml.parentNode) continue
      const tex = readKatexAnnotation(mathml)
      if (!hasHtmlLayer && tex) {
        mathml.replaceWith(doc.createTextNode(`$${tex}$`))
      } else {
        mathml.remove()
      }
    }
  }
}

function insertBlockNewlines(fragment: DocumentFragment, doc: Document): void {
  const brs = Array.from(fragment.querySelectorAll("br"))
  for (const br of brs) {
    br.replaceWith(doc.createTextNode("\n"))
  }

  const allElements = Array.from(fragment.querySelectorAll("*"))
  for (let i = allElements.length - 1; i >= 0; i -= 1) {
    const el = allElements[i]
    if (!el.parentNode) continue
    if (BLOCK_TAG_NAMES.has(el.tagName)) {
      el.before(doc.createTextNode("\n"))
      el.after(doc.createTextNode("\n"))
    }
  }
}

/**
 * Pure extraction helper that clones `range.cloneContents()` into an offscreen
 * DocumentFragment without mutating the live DOM. Restores KaTeX inline/block
 * formulas back to `$...$` / `$$...$$` via `<annotation encoding="application/x-tex">`.
 */
export function extractTextFromRange(range: Range): string {
  const doc = range.startContainer.ownerDocument ?? document
  const commonEl = getElementFromNode(range.commonAncestorContainer)

  // Clone contents offscreen (NEVER mutates the real page DOM).
  const fragment = range.cloneContents()

  // Special case: selection lives entirely inside a single .katex / .katex-display node,
  // so cloneContents() only cloned inner descendants without the outer .katex wrapper.
  const enclosingDisplay = commonEl?.closest(".katex-display") ?? null
  const enclosingKatex = enclosingDisplay ?? commonEl?.closest(".katex") ?? null
  if (enclosingKatex && !fragment.querySelector(".katex, .katex-display")) {
    const tex = readKatexAnnotation(enclosingKatex)
    const clonedHasMathml = Boolean(fragment.querySelector(".katex-mathml"))
    const clonedHtmlText = (() => {
      const probe = fragment.cloneNode(true) as DocumentFragment
      probe.querySelectorAll(".katex-mathml").forEach((n) => n.remove())
      return normalizeExtractedWhitespace(probe.textContent ?? "")
    })()
    const fullHtmlText = normalizeExtractedWhitespace(
      enclosingKatex.querySelector(".katex-html")?.textContent ?? "",
    )

    if (tex && (clonedHasMathml || (fullHtmlText && clonedHtmlText === fullHtmlText))) {
      return enclosingDisplay ? `$$\n${tex}\n$$` : `$${tex}$`
    }
    if (clonedHasMathml) {
      fragment.querySelectorAll(".katex-mathml").forEach((n) => n.remove())
    }
  }

  removeNonContentControls(fragment)
  replaceKatexNodes(fragment, doc)
  insertBlockNewlines(fragment, doc)

  return normalizeExtractedWhitespace(fragment.textContent ?? "")
}

/**
 * Extracts clean, formula-faithful selected text from a DOM Selection.
 * Falls back safely to `selection.toString().trim()` if range extraction returns empty.
 */
export function extractSelectedText(selection: Selection | null): string {
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
    return ""
  }
  try {
    const extracted = extractTextFromRange(selection.getRangeAt(0))
    if (extracted) return extracted
  } catch {
    // Fallback to plain selection text below.
  }
  return selection.toString().trim()
}

/**
 * Cross-platform safe clipboard writer.
 * Prefers `navigator.clipboard.writeText`, falling back to an offscreen
 * `<textarea>` + `document.execCommand("copy")` while restoring selection and
 * always cleaning up temporary DOM nodes.
 */
export async function copyTextSafely(text: string): Promise<boolean> {
  if (!text) return false

  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Fall through to execCommand fallback.
    }
  }

  if (typeof document === "undefined" || !document.body) {
    return false
  }

  const sel = typeof window !== "undefined" ? window.getSelection?.() ?? null : null
  const savedRanges: Range[] = []
  if (sel && sel.rangeCount > 0) {
    for (let i = 0; i < sel.rangeCount; i += 1) {
      try {
        savedRanges.push(sel.getRangeAt(i).cloneRange())
      } catch {
        // ignore invalid range
      }
    }
  }

  const prevActive = document.activeElement instanceof HTMLElement ? document.activeElement : null
  const textarea = document.createElement("textarea")
  textarea.value = text
  textarea.setAttribute("readonly", "")
  textarea.setAttribute("aria-hidden", "true")
  textarea.style.position = "fixed"
  textarea.style.top = "0"
  textarea.style.left = "-9999px"
  textarea.style.width = "1px"
  textarea.style.height = "1px"
  textarea.style.padding = "0"
  textarea.style.border = "0"
  textarea.style.opacity = "0"
  textarea.style.pointerEvents = "none"

  let copied = false
  try {
    document.body.appendChild(textarea)
    textarea.focus({ preventScroll: true })
    textarea.select()
    textarea.setSelectionRange(0, text.length)
    copied = typeof document.execCommand === "function" && document.execCommand("copy")
  } catch {
    copied = false
  } finally {
    textarea.remove()
    if (sel && savedRanges.length > 0) {
      try {
        sel.removeAllRanges()
        for (const r of savedRanges) {
          sel.addRange(r)
        }
      } catch {
        // ignore selection restoration failure
      }
    }
    if (prevActive && prevActive.isConnected && prevActive !== document.body) {
      try {
        prevActive.focus({ preventScroll: true })
      } catch {
        // ignore focus restoration failure
      }
    }
  }

  return copied
}
