import { ReadingTable } from "../ReadingTable"
import { WorkspaceImage } from "../../cloud/Media"
import { safeWebUrl, WebReferenceContext } from "../journal/WebReferences"
import katex, { type KatexOptions } from "katex"
import "katex/dist/katex.min.css"
import { cjk } from "@streamdown/cjk"
import { code as streamdownCode } from "@streamdown/code"
import {
  lazy, Suspense, Children,
  cloneElement,
  createContext,
  isValidElement,
  memo,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import { createPortal } from "react-dom"
import remarkGfm from "remark-gfm"
import { Streamdown, type Components } from "streamdown"
import type { CitationSnapshot } from "../journal/types"
import { MermaidDiagramView } from "../journal/v4/MermaidDiagramView"
import { CopyMorphButton } from "../motion"
import { CodeBlockView } from "./CodeBlockView"
import { useCodePalette } from "./codePaletteContext"
import { detectInlineProseCodeRanges } from "./codePaletteProse"
import { HighlightedInlineCode } from "./HighlightedInlineCode"
import { highlightEvidenceText } from "./evidenceHighlights"
import {
  extractInlineMathPlaceholders,
  normalizeCjkEmphasis,
  splitMarkdownMathSegments,
  splitPlainTextMath,
  type InlineMathToken,
} from "./mathParser"
import { SafeSvgPreview } from "./SafeSvgPreview"
import "./math.css"
import "./richMarkdown.css"

export const BLOCKED_MARKDOWN_ELEMENTS = [
  "img",
  "a",
  "iframe",
  "script",
  "object",
  "embed",
  "form",
  "textarea",
  "select",
  "button",
  "style",
  "link",
  "meta",
]

const LOCAL_NOTE_ASSET_URL_RE =
  /^\/api\/v1\/notebooks\/[0-9a-f-]{36}\/note-assets\/[0-9a-f-]{36}\/content$/i
const LOCAL_SOURCE_LINK_RE = /^sn-source:\/\/([0-9a-f-]{36})$/i

// Disable single-tilde strikethrough (~1~4 ... 5~8) on BOTH remark-gfm and @streamdown/cjk's
// remark-cjk-friendly-gfm-strikethrough so Chinese numeric ranges like 1~4 never become <del>,
// while standard double-tilde ~~strikethrough~~ continues to work (including next to CJK punctuation).
const SAFE_CJK_PLUGIN: typeof cjk = {
  ...cjk,
  remarkPluginsAfter: (cjk.remarkPluginsAfter ?? []).map((plugin, idx, arr) =>
    idx === arr.length - 1 ? ([plugin, { singleTilde: false }] as unknown as (typeof arr)[number]) : plugin,
  ),
}

const STREAMDOWN_PLUGINS = {
  code: streamdownCode,
  cjk: SAFE_CJK_PLUGIN,
} as const

function stripMdastHtmlNodes(node: { type?: string; children?: unknown[] }) {
  if (!Array.isArray(node.children)) return
  node.children = node.children.filter((child) => {
    const typed = child as { type?: string; children?: unknown[] }
    if (typed.type === "html") return false
    stripMdastHtmlNodes(typed)
    return true
  })
}

const remarkStripRawHtml = () => (tree: { type?: string; children?: unknown[] }) => {
  stripMdastHtmlNodes(tree)
}

const STREAMDOWN_REMARK_PLUGINS: NonNullable<React.ComponentProps<typeof Streamdown>["remarkPlugins"]> = [
  [remarkGfm, { singleTilde: false }],
  remarkStripRawHtml,
]
const EMPTY_REHYPE_PLUGINS: NonNullable<React.ComponentProps<typeof Streamdown>["rehypePlugins"]> = []

function InlineCode({ children, className }: { children?: ReactNode; className?: string }) {
  return <HighlightedInlineCode className={className}>{children}</HighlightedInlineCode>
}

function katexStrictPolicy(errorCode: string): "ignore" | "error" {
  if (
    errorCode === "unicodeTextInMathMode" ||
    errorCode === "newLineInDisplayMode" ||
    errorCode === "unknownSymbol" ||
    errorCode === "mathVsTextUnits" ||
    errorCode === "commentAtEnd" ||
    errorCode === "latinEnhancement"
  ) {
    return "ignore"
  }
  return "error"
}

const UNICODE_MATH_MAP: ReadonlyArray<readonly [RegExp, string]> = [
  [/[\u2018\u2019\u2032\u00B4]/g, "'"],
  [/\u2033/g, "''"],
  [/\u2212/g, "-"],
  [/[\u200B-\u200D\uFEFF]/g, ""],
  [/\u00A0/g, " "],
  [/\u2264/g, "\\le "],
  [/\u2265/g, "\\ge "],
  [/\u2A7D/g, "\\leqslant "],
  [/\u2A7E/g, "\\geqslant "],
  [/\u2260/g, "\\ne "],
  [/\u2248/g, "\\approx "],
  [/\u221E/g, "\\infty "],
  [/\u2192/g, "\\to "],
  [/\u21D2/g, "\\Rightarrow "],
  [/\u21D4/g, "\\Leftrightarrow "],
  [/\u2208/g, "\\in "],
  [/\u2209/g, "\\notin "],
  [/\u2205/g, "\\emptyset "],
  [/\u00D7/g, "\\times "],
  [/\u00B7/g, "\\cdot "],
  [/\u00B1/g, "\\pm "],
]

const FULLWIDTH_MATH_PUNCT_MAP: ReadonlyArray<readonly [RegExp, string]> = [
  [/（/g, "("],
  [/）/g, ")"],
  [/，/g, ", "],
  [/；/g, "; "],
  [/：/g, ":"],
  [/＝/g, "="],
  [/＋/g, "+"],
  [/－/g, "-"],
  [/＜/g, "<"],
  [/＞/g, ">"],
]

/**
 * Normalize common LLM Unicode slips inside LaTeX math mode (e.g. smart quotes
 * `‘`/`’` used as primes in `$\alpha \sim \alpha‘$`, full-width punctuation, or
 * raw Unicode math glyphs) while leaving `\text{...}` content intact.
 */
export function normalizeLatexForKatex(expression: string): string {
  if (!expression) return expression
  const applyOutsideText = (src: string, rules: ReadonlyArray<readonly [RegExp, string]>): string => {
    // Split out simple `\text{...}` spans so prose inside \text{} is not mangled
    const parts = src.split(/(\\text\{[^{}]*\})/g)
    return parts
      .map((part, idx) => {
        if (idx % 2 === 1) return part
        let out = part
        for (const [re, repl] of rules) {
          out = out.replace(re, repl)
        }
        return out
      })
      .join("")
  }
  const pass1 = applyOutsideText(expression, UNICODE_MATH_MAP)
  return applyOutsideText(pass1, FULLWIDTH_MATH_PUNCT_MAP)
}

/**
 * Promote top-level `\frac` in inline math to `\dfrac` so inline fractions in Chinese
 * prose and quiz/study cards stay full-size and legible (never crushed to 70%/50% scriptsize),
 * while preserving `\frac` inside superscripts/subscripts (`e^{\frac{1}{2}}`), nested fractions,
 * explicit `\tfrac`, and `\text{...}`.
 */
export function promoteInlineLatexReadability(expression: string): string {
  if (!expression || !expression.includes("\\frac")) return expression
  const len = expression.length
  let out = ""
  let i = 0
  // Track brace frames: 'normal' | 'script' | 'frac' | 'text'
  const braceStack: Array<"normal" | "script" | "frac" | "text"> = []
  let scriptDepth = 0
  let fracDepth = 0
  let textDepth = 0
  // Pending special brace kinds for upcoming `{...}` arguments
  const pendingBraces: Array<"script" | "frac" | "text"> = []

  const readBraceGroupCount = (cmd: string): "frac" | "text" | null => {
    if (cmd === "\\frac" || cmd === "\\dfrac" || cmd === "\\tfrac" || cmd === "\\cfrac") {
      return "frac"
    }
    if (cmd === "\\text" || cmd === "\\textrm" || cmd === "\\textbf" || cmd === "\\textit" || cmd === "\\operatorname") {
      return "text"
    }
    return null
  }

  while (i < len) {
    const ch = expression[i]

    if (ch === "\\" && i + 1 < len) {
      let j = i + 1
      if (/[a-zA-Z]/.test(expression[j])) {
        while (j < len && /[a-zA-Z]/.test(expression[j])) j += 1
      } else {
        j += 1
      }
      const cmd = expression.slice(i, j)
      const kind = readBraceGroupCount(cmd)
      if (cmd === "\\frac" && scriptDepth === 0 && fracDepth === 0 && textDepth === 0) {
        out += "\\dfrac"
        pendingBraces.push("frac", "frac")
      } else {
        out += cmd
        if (kind === "frac") {
          pendingBraces.push("frac", "frac")
        } else if (kind === "text") {
          pendingBraces.push("text")
        }
      }
      i = j
      continue
    }

    if ((ch === "^" || ch === "_") && textDepth === 0) {
      out += ch
      let look = i + 1
      while (look < len && expression[look] === " ") look += 1
      if (look < len && expression[look] === "{") {
        pendingBraces.push("script")
      }
      i += 1
      continue
    }

    if (ch === "{") {
      const nextKind = pendingBraces.shift() ?? "normal"
      braceStack.push(nextKind)
      if (nextKind === "script") scriptDepth += 1
      else if (nextKind === "frac") fracDepth += 1
      else if (nextKind === "text") textDepth += 1
      out += ch
      i += 1
      continue
    }

    if (ch === "}") {
      const popped = braceStack.pop()
      if (popped === "script") scriptDepth = Math.max(0, scriptDepth - 1)
      else if (popped === "frac") fracDepth = Math.max(0, fracDepth - 1)
      else if (popped === "text") textDepth = Math.max(0, textDepth - 1)
      out += ch
      i += 1
      continue
    }

    // If a non-whitespace token appears where a pending brace wasn't opened, clear stale pending flag
    if (ch !== " " && ch !== "\t" && ch !== "\n" && pendingBraces.length > 0 && pendingBraces[0] === "script") {
      pendingBraces.shift()
    }

    out += ch
    i += 1
  }

  return out
}

export function createKatexOptions(displayMode: boolean): KatexOptions {
  return {
    displayMode,
    throwOnError: true,
    trust: false,
    strict: katexStrictPolicy,
    maxExpand: 200,
    maxSize: 15,
  }
}

const MAX_KATEX_CACHE_SIZE = 512
const katexHtmlCache = new Map<string, { ok: true; html: string } | { ok: false }>()

export function renderKatexHtml(
  expression: string,
  displayMode: boolean,
): { ok: true; html: string } | { ok: false } {
  const cacheKey = `${displayMode ? "D" : "I"}:${expression}`
  const cached = katexHtmlCache.get(cacheKey)
  if (cached) {
    katexHtmlCache.delete(cacheKey)
    katexHtmlCache.set(cacheKey, cached)
    return cached
  }
  const normalizedBase = normalizeLatexForKatex(expression)
  const normalized = displayMode ? normalizedBase : promoteInlineLatexReadability(normalizedBase)
  let result: { ok: true; html: string } | { ok: false }
  try {
    const html = katex.renderToString(normalized, createKatexOptions(displayMode))
    result = { ok: true, html }
  } catch {
    try {
      // Secondary retry with strict: "ignore" while keeping trust: false & resource limits intact
      const html = katex.renderToString(normalized, {
        ...createKatexOptions(displayMode),
        strict: "ignore",
      })
      result = { ok: true, html }
    } catch {
      result = { ok: false }
    }
  }
  if (katexHtmlCache.size >= MAX_KATEX_CACHE_SIZE) {
    const oldestKey = katexHtmlCache.keys().next().value
    if (oldestKey !== undefined) {
      katexHtmlCache.delete(oldestKey)
    }
  }
  katexHtmlCache.set(cacheKey, result)
  return result
}

const useIsomorphicLayoutEffect = typeof window !== "undefined" ? useLayoutEffect : useEffect

export const KatexMath = memo(function KatexMath({
  expression,
  raw,
  displayMode,
  inlineContainer = false,
}: {
  expression: string
  raw: string
  displayMode: boolean
  inlineContainer?: boolean
}) {
  const blockRef = useRef<HTMLDivElement>(null)
  const spanRef = useRef<HTMLSpanElement>(null)
  const [copied, setCopied] = useState(false)

  const [inMessage,setInMessage]=useState(false)
  const useBlockElement = displayMode && !inlineContainer

  useIsomorphicLayoutEffect(() => {
    const el = useBlockElement ? blockRef.current : spanRef.current
    if (!el) return
    if(useBlockElement) setInMessage(!!el.closest(".sn-journal-message"))
    const rendered = renderKatexHtml(expression, displayMode)
    if (rendered.ok) {
      el.innerHTML = rendered.html
      el.setAttribute("data-math-rendered", "katex")
      // Only KaTeX top-level bases are break opportunities. Never reparse a
      // substring: fractions, environments, delimiters and scripts stay intact.
      const row = el.querySelector<HTMLElement>(".katex-html")
      if (row && row.children.length>1 && !row.querySelector(":scope > .tag"))
        row.classList.add("fusion-math-row")
      el.removeAttribute("data-math-fallback")
    } else {
      el.textContent = raw
      el.setAttribute("data-math-fallback", "raw")
      el.removeAttribute("data-math-rendered")
    }
  }, [displayMode, expression, raw, useBlockElement])

  useEffect(() => {
    const el = useBlockElement ? blockRef.current : spanRef.current
    if (!el || !el.closest("[data-fusion]") || typeof ResizeObserver === "undefined") return
    const parent = el.parentElement
    if (!parent) return
    const measure = () => {
      const row=el.querySelector<HTMLElement>(".katex-html")
      if (!row) return
      const width=Array.from(row.children).reduce((s,child)=>s+child.getBoundingClientRect().width,0)
      const long = width > parent.clientWidth && parent.clientWidth > 0
      el.classList.toggle("fusion-long",long)
      if (long && el.closest("[data-fusion]:not([data-fusion=desktop])") && !el.closest("button,a")) {
        el.tabIndex = 0
        el.setAttribute("aria-haspopup","dialog")
      } else {
        el.removeAttribute("tabindex")
        el.removeAttribute("aria-haspopup")
      }
    }
    const observer=new ResizeObserver(measure)
    observer.observe(parent)
    measure()
    let activeDialog:HTMLDialogElement|undefined
    const open=()=>{
      if (!el.closest("[data-fusion]:not([data-fusion=desktop])") || el.closest("button,a")) return
      const dialog=document.createElement("dialog")
      activeDialog=dialog
      dialog.className="fusion-formula"
      dialog.setAttribute("aria-label","查看公式")
      const content=document.createElement("div")
      const math=el.querySelector(".katex")
      if(math) content.append(math.cloneNode(true))
      else content.textContent=raw
      const scale=document.createElement("input")
      scale.type="range";scale.min="80";scale.max="300";scale.value="140"
      scale.setAttribute("aria-label","公式缩放")
      content.style.fontSize="140%"
      scale.oninput=()=>{content.style.fontSize=scale.value+"%"}
      const close=document.createElement("button")
      close.textContent="关闭"
      close.onclick=()=>dialog.close()
      const copy=document.createElement("button")
      copy.textContent="复制 LaTeX"
      copy.onclick=async()=>{
        try {await navigator.clipboard.writeText(expression);copy.textContent="已复制"}
        catch {content.textContent=expression}
      }
      dialog.append(close)
      if (!el.closest(".sn-journal-message")) dialog.append(copy)
      if (el.hasAttribute("aria-haspopup")) dialog.append(scale)
      dialog.append(content)
      dialog.onclose=()=>dialog.remove()
      el.closest("[data-fusion]")!.append(dialog)
      dialog.showModal()
    }
    const activate = (event: Event) => {
      if (event instanceof KeyboardEvent && event.key === "Enter" && el.tabIndex === 0) {
        event.preventDefault()
        open()
      }
    }
    const tap=()=>{if(el.tabIndex===0 && !activeDialog?.open && !window.getSelection()?.toString())open()}
    el.addEventListener("click",tap)
    el.addEventListener("keydown",activate)
    const menu=(event:MouseEvent)=>{
      if (!el.closest("[data-fusion]:not([data-fusion=desktop])") || el.closest("button,a"))return
      event.preventDefault()
      if (!activeDialog?.open)open()
    }
    el.addEventListener("contextmenu",menu)
    return ()=>{
      observer.disconnect()
      el.removeEventListener("click",tap)
      el.removeEventListener("keydown",activate)
      el.removeEventListener("contextmenu",menu)
      activeDialog?.remove()
    }
  },[expression,raw,useBlockElement])

  async function handleCopyLatex() {
    try {
      await navigator.clipboard.writeText(expression)
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1800)
    } catch {
      // Ignore clipboard failures
    }
  }

  if (useBlockElement) {
    return (
      <div className="sn-math-block-wrap">
        {!inMessage && <CopyMorphButton
          className="sn-math-copy-btn"
          label="复制 LaTeX"
          copiedLabel="已复制 LaTeX"
          ariaLabel="复制 LaTeX 公式"
          copied={copied}
          onCopy={handleCopyLatex}
        />}
        <div
          ref={blockRef}
          className="sn-math-block sn-journal-math-block"
          data-math-mode="display"
        >
          {raw}
        </div>
      </div>
    )
  }

  return (
    <span
      ref={spanRef}
      className={
        displayMode
          ? "sn-math-block sn-math-block-inline sn-journal-math-block"
          : "sn-math-inline sn-journal-math-inline"
      }
      data-math-mode={displayMode ? "display" : "inline"}
    >
      {raw}
    </span>
  )
})

const INLINE_CITATION_RE = /\[((?:[SC]\d+)(?:\s*,\s*[SC]\d+)*)\]|【((?:[SC]\d+)(?:\s*,\s*[SC]\d+)*)】/g
const HIDDEN_CITATION_STRIP_RE = /[ \t]*(?:\[(?:[SC]\d+)(?:\s*,\s*[SC]\d+)*\]|【(?:[SC]\d+)(?:\s*,\s*[SC]\d+)*】)+/g
// At the start of a sentence a citation can be the noun in “[S2] 中提到…”.
const CITATION_SUBJECT_RE = new RegExp(
  `(^|[。！？；\\n])${HIDDEN_CITATION_STRIP_RE.source}[ \\t]*(?=中(?:该|的|只|仅|提到|给出|记录|注明|指出|显示|未|没有|明确|所述))`,
  "g",
)
const SPACE_BEFORE_CJK_PUNCT_RE = /[ \t]+([，。；：、！？）】》.,;!?])/g

export type CitationDisplayMode = "inline" | "hidden"

const BOOK_MARK_HIGHLIGHT_RE = /==(?=\S)([^=\n]{1,220}?(?<=\S))==/g

function renderTextWithBookHighlights(
  text: string,
  keyPrefix: string,
  matchTerms?: readonly string[],
): ReactNode {
  if (!text || !text.includes("==")) {
    return highlightEvidenceText(text, matchTerms)
  }
  BOOK_MARK_HIGHLIGHT_RE.lastIndex = 0
  let match: RegExpExecArray | null
  let lastIndex = 0
  const parts: ReactNode[] = []
  while ((match = BOOK_MARK_HIGHLIGHT_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(highlightEvidenceText(text.slice(lastIndex, match.index), matchTerms))
    }
    parts.push(
      <mark key={`${keyPrefix}-hl-${match.index}`} className="sn-book-hl">
        {highlightEvidenceText(match[1], matchTerms)}
      </mark>,
    )
    lastIndex = match.index + match[0].length
  }
  if (parts.length === 0) {
    return highlightEvidenceText(text, matchTerms)
  }
  if (lastIndex < text.length) {
    parts.push(highlightEvidenceText(text.slice(lastIndex), matchTerms))
  }
  return parts
}

function renderTextWithOptionalProseCode(
  text: string,
  keyPrefix: string,
  matchTerms?: readonly string[],
  proseCodeLang?: string | null,
): ReactNode {
  if (!proseCodeLang || !text) {
    return renderTextWithBookHighlights(text, keyPrefix, matchTerms)
  }
  const ranges = detectInlineProseCodeRanges(text, proseCodeLang)
  if (ranges.length === 0) {
    return renderTextWithBookHighlights(text, keyPrefix, matchTerms)
  }
  const out: ReactNode[] = []
  let pos = 0
  ranges.forEach((rng, idx) => {
    if (rng.from > pos) {
      out.push(renderTextWithBookHighlights(text.slice(pos, rng.from), `${keyPrefix}-b-${idx}`, matchTerms))
    }
    const snippet = text.slice(rng.from, rng.to)
    out.push(
      <HighlightedInlineCode
        key={`${keyPrefix}-prose-${idx}`}
        languageOverride={proseCodeLang}
        isProse
      >
        {snippet}
      </HighlightedInlineCode>,
    )
    pos = rng.to
  })
  if (pos < text.length) {
    out.push(renderTextWithBookHighlights(text.slice(pos), `${keyPrefix}-btail`, matchTerms))
  }
  return out
}

function renderPlainTextWithCitations(
  text: string,
  keyPrefix: string,
  matchTerms?: readonly string[],
  citations?: ReadonlyMap<string, CitationSnapshot>,
  onOpenCitation?: (snapshot: CitationSnapshot) => void,
  messageId?: string,
  citationDisplay: CitationDisplayMode = "inline",
  proseCodeLang?: string | null,
): ReactNode {
  if (citationDisplay === "hidden") {
    if (text.includes("[S") || text.includes("[C") || text.includes("【S") || text.includes("【C")) {
      const stripped = text
        .replace(CITATION_SUBJECT_RE, "$1资料")
        .replace(HIDDEN_CITATION_STRIP_RE, "")
        .replace(SPACE_BEFORE_CJK_PUNCT_RE, "$1")
      return renderTextWithOptionalProseCode(stripped, keyPrefix, matchTerms, proseCodeLang)
    }
    return renderTextWithOptionalProseCode(text, keyPrefix, matchTerms, proseCodeLang)
  }

  if (
    !citations ||
    citations.size === 0 ||
    (!text.includes("[C") && !text.includes("[S") && !text.includes("【S") && !text.includes("【C"))
  ) {
    return renderTextWithOptionalProseCode(text, keyPrefix, matchTerms, proseCodeLang)
  }

  INLINE_CITATION_RE.lastIndex = 0
  let match: RegExpExecArray | null
  let lastIndex = 0
  const nodes: ReactNode[] = []

  while ((match = INLINE_CITATION_RE.exec(text)) !== null) {
    const rawGroup = match[1] || match[2] || ""
    const ids = rawGroup
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean)
    const snapshots = ids
      .map((id) => citations.get(id))
      .filter((s): s is CitationSnapshot => Boolean(s))
    if (snapshots.length === 0) continue

    if (match.index > lastIndex) {
      nodes.push(
        renderTextWithOptionalProseCode(
          text.slice(lastIndex, match.index),
          `${keyPrefix}-seg-${lastIndex}`,
          matchTerms,
          proseCodeLang,
        ),
      )
    }

    snapshots.forEach((snap, sIdx) => {
      nodes.push(
        <button
          key={`${keyPrefix}-cit-${match!.index}-${sIdx}-${snap.citation_id}`}
          type="button"
          className="sn-v4-citation-chip"
          title={`${snap.filename}（${snap.citation_id}）`}
          aria-label={`查看引用 ${snap.citation_id}：${snap.filename}`}
          onClick={() => {
            if (onOpenCitation) {
              onOpenCitation(snap)
              return
            }
            if (messageId) {
              const panel = document.getElementById(`answer-citations-${messageId}`)
              if (panel instanceof HTMLDetailsElement) panel.open = true
              const target = document.getElementById(
                `answer-citations-${messageId}-${snap.citation_id}`,
              )
              target?.focus({ preventScroll: true })
              target?.scrollIntoView({ block: "nearest" })
            }
          }}
        >
          [{snap.citation_id}]
        </button>,
      )
    })

    lastIndex = match.index + match[0].length
  }

  if (nodes.length === 0) {
    return renderTextWithOptionalProseCode(text, keyPrefix, matchTerms, proseCodeLang)
  }
  if (lastIndex < text.length) {
    nodes.push(
      renderTextWithOptionalProseCode(
        text.slice(lastIndex),
        `${keyPrefix}-tail`,
        matchTerms,
        proseCodeLang,
      ),
    )
  }
  return nodes
}

// Some models append a source list inside the final math delimiters. Only lift
// known references after a numeric result or unit, never interval operands.
function MathWithCitations({
  expression, raw, displayMode, inlineContainer, citations, citationDisplay, onOpenCitation, messageId,
}: {
  expression: string
  raw: string
  displayMode: boolean
  inlineContainer?: boolean
} & Pick<SafeMarkdownContentProps, "citations" | "citationDisplay" | "onOpenCitation" | "messageId">) {
  const tail = citations?.size && /\s+(\[[SC]\d+(?:\s*,\s*[SC]\d+)*\])\s*$/.exec(expression)
  const formula = tail && expression.slice(0, tail.index).trimEnd()
  if (tail && formula && /(?:\d|\\%|\\(?:text|mathrm)\{[^{}]*\})$/.test(formula)
      && tail[1].slice(1, -1).split(",").every(id => citations?.has(id.trim()))) {
    return <>
      <KatexMath expression={formula} raw={raw.replace(tail[0], "")} displayMode={displayMode} inlineContainer={inlineContainer} />
      {renderPlainTextWithCitations(tail[1], "math-tail", undefined, citations, onOpenCitation, messageId, citationDisplay)}
    </>
  }
  return <KatexMath expression={expression} raw={raw} displayMode={displayMode} inlineContainer={inlineContainer} />
}

function replacePlaceholdersInText(
  text: string,
  tokens: ReadonlyMap<string, InlineMathToken>,
  tokenPattern: RegExp | null,
  keyPrefix: string,
  matchTerms?: readonly string[],
  citations?: ReadonlyMap<string, CitationSnapshot>,
  onOpenCitation?: (snapshot: CitationSnapshot) => void,
  messageId?: string,
  citationDisplay: CitationDisplayMode = "inline",
  proseCodeLang?: string | null,
): ReactNode {
  if (!tokenPattern || tokens.size === 0) {
    return renderPlainTextWithCitations(
      text,
      keyPrefix,
      matchTerms,
      citations,
      onOpenCitation,
      messageId,
      citationDisplay,
      proseCodeLang,
    )
  }
  tokenPattern.lastIndex = 0
  let match: RegExpExecArray | null
  let lastIndex = 0
  const parts: ReactNode[] = []

  while ((match = tokenPattern.exec(text)) !== null) {
    const token = tokens.get(match[0])
    if (!token) continue
    if (match.index > lastIndex) {
      parts.push(
        renderPlainTextWithCitations(
          text.slice(lastIndex, match.index),
          `${keyPrefix}-p-${lastIndex}`,
          matchTerms,
          citations,
          onOpenCitation,
          messageId,
          citationDisplay,
          proseCodeLang,
        ),
      )
    }
    parts.push(
      <MathWithCitations
        citations={citations} citationDisplay={citationDisplay} onOpenCitation={onOpenCitation} messageId={messageId}
        key={`${keyPrefix}-m-${match.index}`}
        expression={token.expression}
        raw={token.raw}
        displayMode={token.displayMode}
        inlineContainer={true}
      />,
    )
    lastIndex = match.index + match[0].length
  }

  if (parts.length === 0) {
    return renderPlainTextWithCitations(
      text,
      keyPrefix,
      matchTerms,
      citations,
      onOpenCitation,
      messageId,
      citationDisplay,
      proseCodeLang,
    )
  }
  if (lastIndex < text.length) {
    parts.push(
      renderPlainTextWithCitations(
        text.slice(lastIndex),
        `${keyPrefix}-tail`,
        matchTerms,
        citations,
        onOpenCitation,
        messageId,
        citationDisplay,
        proseCodeLang,
      ),
    )
  }
  return parts
}

function childrenMayContainBookHighlight(children: ReactNode): boolean {
  if (typeof children === "string") return children.includes("==")
  if (Array.isArray(children)) return children.some(childrenMayContainBookHighlight)
  if (isValidElement<{ children?: ReactNode }>(children)) {
    if (
      children.type === "code" ||
      children.type === InlineCode ||
      children.type === HighlightedInlineCode ||
      children.type === "pre"
    ) {
      return false
    }
    return childrenMayContainBookHighlight(children.props.children)
  }
  return false
}

function mapChildrenWithMathTokens(
  children: ReactNode,
  tokens: ReadonlyMap<string, InlineMathToken>,
  tokenPattern: RegExp | null,
  keyPrefix: string,
  matchTerms?: readonly string[],
  citations?: ReadonlyMap<string, CitationSnapshot>,
  onOpenCitation?: (snapshot: CitationSnapshot) => void,
  messageId?: string,
  citationDisplay: CitationDisplayMode = "inline",
  proseCodeLang?: string | null,
  web?: React.ContextType<typeof WebReferenceContext>,
): ReactNode {
  if (
    !web &&
    !tokenPattern &&
    !matchTerms?.length &&
    citationDisplay !== "hidden" &&
    (!citations || citations.size === 0) &&
    !proseCodeLang &&
    !childrenMayContainBookHighlight(children)
  ) {
    return children
  }
  return Children.map(children, (child, idx) => {
    if (typeof child === "string") {
      const render = (text: string) => replacePlaceholdersInText(
        text,
        tokens,
        tokenPattern,
        `${keyPrefix}-${idx}`,
        matchTerms,
        citations,
        onOpenCitation,
        messageId,
        citationDisplay,
        proseCodeLang,
      )
      if (!web || !child.includes("[W")) return render(child)
      return child.split(/(\[W\d+\])/g).map((part, i) => {
        const ref = i % 2 && web.refs.find(item => item.citation_id === part.slice(1, -1))
        if (!ref) return render(part)
        return <button type="button" className="sn-web-inline" key={i}
          aria-controls={web.panelId} title={ref.title + " · " + ref.domain}
          onClick={() => web.reveal(ref.citation_id)}>{part}</button>
      })
    }
    if (isValidElement<{ children?: ReactNode }>(child)) {
      if (
        child.type === "code" ||
        child.type === InlineCode ||
        child.type === HighlightedInlineCode ||
        child.type === "pre" ||
        child.type === "ul" ||
        child.type === "ol"
      ) {
        return child
      }
      if (child.props.children !== undefined) {
        return cloneElement(child, {
          children: mapChildrenWithMathTokens(
            child.props.children,
            tokens,
            tokenPattern,
            `${keyPrefix}-${idx}`,
            matchTerms,
            citations,
            onOpenCitation,
            messageId,
            citationDisplay,
            proseCodeLang,
            child.type === StableAnchor || child.type === "a" ? null : web,
          ),
        })
      }
    }
    return child
  })
}

type BlockNode = {
  position?: {
    start: { line: number; offset?: number }
    end: { line: number; offset?: number }
  }
}

interface MarkdownRenderCtxValue {
  tokens: ReadonlyMap<string, InlineMathToken>
  tokenPattern: RegExp | null
  matchTerms?: readonly string[]
  citations?: ReadonlyMap<string, CitationSnapshot>
  citationDisplay: CitationDisplayMode
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  messageId?: string
  streaming: boolean
  allowLocalNoteImages: boolean
  onZoomLocalImage?: (src: string, alt: string) => void
  onOpenSourceLink?: (sourceId: string) => void
  getCitationAttrs: (node?: BlockNode) => { "data-markdown-citation": "true" | undefined }
}

const EMPTY_TOKENS_MAP: ReadonlyMap<string, InlineMathToken> = new Map()
const NOOP_CITATION_ATTRS = () => ({ "data-markdown-citation": undefined as "true" | undefined })

const MarkdownRenderContext = createContext<MarkdownRenderCtxValue>({
  tokens: EMPTY_TOKENS_MAP,
  tokenPattern: null,
  citationDisplay: "inline",
  streaming: false,
  allowLocalNoteImages: false,
  getCitationAttrs: NOOP_CITATION_ATTRS,
})

function useFormattedChildren(children: ReactNode, tag: string): ReactNode {
  const ctx = useContext(MarkdownRenderContext)
  const web = useContext(WebReferenceContext)
  const palette = useCodePalette()
  const proseCodeLang =
    !ctx.streaming && palette.proseInlineEnabled ? palette.courseLanguage : null
  return mapChildrenWithMathTokens(
    children,
    ctx.tokens,
    ctx.tokenPattern,
    tag,
    ctx.matchTerms,
    ctx.citations,
    ctx.onOpenCitation,
    ctx.messageId,
    ctx.citationDisplay,
    proseCodeLang,
    web,
  )
}

function StableP({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  const mapped = useFormattedChildren(children, "p")
  return <p {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{mapped}</p>
}
function StableBlockquote({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  const mapped = useFormattedChildren(children, "blockquote")
  return <blockquote {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{mapped}</blockquote>
}
function StableH1({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return <h1 {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{useFormattedChildren(children, "h1")}</h1>
}
function StableH2({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return <h2 {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{useFormattedChildren(children, "h2")}</h2>
}
function StableH3({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return <h3 {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{useFormattedChildren(children, "h3")}</h3>
}
function StableH4({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return <h4 {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{useFormattedChildren(children, "h4")}</h4>
}
function StableH5({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return <h5 {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{useFormattedChildren(children, "h5")}</h5>
}
function StableH6({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return <h6 {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{useFormattedChildren(children, "h6")}</h6>
}
function StableLi({ children, className, node }: { children?: ReactNode; className?: string; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return (
    <li className={className} {...ctx.getCitationAttrs(node as BlockNode | undefined)}>
      {useFormattedChildren(children, "li")}
    </li>
  )
}
function StableUl({ children, className }: { children?: ReactNode; className?: string }) {
  return <ul className={className}>{children}</ul>
}
function StableOl({ children, className, start }: { children?: ReactNode; className?: string; start?: number }) {
  return <ol className={className} start={start}>{children}</ol>
}
function StableStrong({ children }: { children?: ReactNode }) {
  return <strong>{children}</strong>
}
function StableEm({ children }: { children?: ReactNode }) {
  return <em>{children}</em>
}
function StableHr() {
  return <hr />
}
function StableThead({ children }: { children?: ReactNode }) {
  return <thead>{children}</thead>
}
function StableTbody({ children }: { children?: ReactNode }) {
  return <tbody>{children}</tbody>
}
function StableTr({ children }: { children?: ReactNode }) {
  return <tr>{children}</tr>
}
function StableTd({ children, style }: { children?: ReactNode; style?: React.CSSProperties }) {
  return <td style={style}>{useFormattedChildren(children, "td")}</td>
}
function StableTh({ children, style }: { children?: ReactNode; style?: React.CSSProperties }) {
  return (
    <th scope="col" style={style}>
      {useFormattedChildren(children, "th")}
    </th>
  )
}
const MarkdownChart=lazy(()=>import("../journal/v4/registry").then(module=>({default:module.EChartPanel})))
function StableTable({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  return (
    <ReadingTable><table {...ctx.getCitationAttrs(node as BlockNode | undefined)}>{children}</table>
    </ReadingTable>
  )
}
function StablePre({ children, node }: { children?: ReactNode; node?: unknown }) {
  const ctx = useContext(MarkdownRenderContext)
  const attrs = ctx.getCitationAttrs(node as BlockNode | undefined)
  const decorate = (result: ReactNode) =>
    attrs["data-markdown-citation"] ? <div {...attrs}>{result}</div> : result
  const childArray = Children.toArray(children)
  const onlyChild = childArray.length === 1 ? childArray[0] : null
  if (
    isValidElement<{ className?: string; children?: ReactNode }>(onlyChild) &&
    (onlyChild.type === "code" || onlyChild.type === InlineCode)
  ) {
    const className =
      typeof onlyChild.props.className === "string" ? onlyChild.props.className : ""
    const langMatch = /language-([A-Za-z0-9_+-]+)/i.exec(className)
    const language = langMatch ? langMatch[1].toLowerCase() : undefined
    const rawCode =
      typeof onlyChild.props.children === "string"
        ? onlyChild.props.children
        : Array.isArray(onlyChild.props.children)
          ? onlyChild.props.children
              .map((part) => (typeof part === "string" ? part : ""))
              .join("")
          : ""
    if(language==="chart" && !ctx.streaming && rawCode.length<100000){
      try {
        const data=JSON.parse(rawCode)
        if(Array.isArray(data?.categories) && data.categories.length<=300 && data.categories.every((s:unknown)=>typeof s==="string") &&
          Array.isArray(data.series) && data.series.length<=20 && data.series.every((s:{values?:unknown[]})=>
            Array.isArray(s?.values) && s.values.length===data.categories.length && s.values.every(Number.isFinite))){
          return decorate(<Suspense fallback={<p>正在绘图…</p>}><MarkdownChart
            title={data.title} categories={data.categories} chartType={typeof data.chartType==="string"?data.chartType:"bar"}
            xLabel={data.xLabel} yLabel={data.yLabel} yUnit={data.yUnit}
            series={data.series.map(({name,values}:{name:string,values:number[]})=>({name,values}))}/></Suspense>)
        }
      }catch{/* Preserve malformed input as code. */}
    }
    if (language === "mermaid" && rawCode.trim()) {
      if (ctx.streaming) {
        return decorate(
          <div className="sn-v4-loading-inline" role="status">
            <span className="sn-v4-loading-dot" aria-hidden="true" />
            <span>正在绘制结构图…</span>
          </div>,
        )
      }
      return decorate(<MermaidDiagramView chart={rawCode} />)
    }
    if (language === "svg" || (!language && /^\s*<svg[\s>]/i.test(rawCode))) {
      if (ctx.streaming && !/<\/svg>\s*$/i.test(rawCode)) {
        return decorate(
          <div className="sn-v4-loading-inline" role="status">
            <span className="sn-v4-loading-dot" aria-hidden="true" />
            <span>正在绘制矢量图…</span>
          </div>,
        )
      }
      return decorate(<SafeSvgPreview code={rawCode} />)
    }
    if (rawCode) {
      return decorate(<CodeBlockView code={rawCode} language={language} />)
    }
  }
  return <pre {...attrs}>{children}</pre>
}
function StableInput({ node }: { node?: unknown }) {
  const props = (node as { properties?: Record<string, unknown> } | undefined)?.properties
  return props?.type === "checkbox" && props?.disabled === true ? (
    <input type="checkbox" disabled checked={props.checked === true} />
  ) : null
}

/**
 * Constant module-level component map passed to Streamdown.
 * Never recreated per token, so React never unmounts/remounts streaming paragraphs,
 * tables, code blocks, or KaTeX formulas on incoming tokens.
 */
function StableImg({ src, alt }: { src?: string; alt?: string }) {
  const ctx = useContext(MarkdownRenderContext)
  if (!ctx.allowLocalNoteImages || typeof src !== "string" || !LOCAL_NOTE_ASSET_URL_RE.test(src)) {
    return null
  }
  const cleanAlt = typeof alt === "string" && alt.trim() ? alt.trim() : "笔记配图"
  return (
    <span className="sn-note-inline-img-wrap">
      <button
        type="button"
        className="sn-note-inline-img-btn"
        title={`点击放大查看：${cleanAlt}`}
        onClick={() => ctx.onZoomLocalImage?.(src, cleanAlt)}
      >
        <WorkspaceImage src={src} alt={cleanAlt} className="sn-note-inline-img" loading="lazy" />
      </button>
    </span>
  )
}

function StableAnchor({ href, children }: { href?: string; children?: ReactNode }) {
  const ctx = useContext(MarkdownRenderContext)
  const match =
    ctx.onOpenSourceLink && typeof href === "string"
      ? href.match(LOCAL_SOURCE_LINK_RE)
      : null
  if (!match) {
    const web = safeWebUrl(href)
    if (web && typeof children === "string" && /^W[1-8] · /.test(children)
        && children.slice(5) === web.hostname.replace(/\.$/, "")) {
      return <a href={web.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{children}</a>
    }
    return <span>{children}</span>
  }
  const sourceId = match[1]
  return (
    <button
      type="button"
      className="sn-note-source-link"
      title="在新标签页打开该课程资料"
      onClick={() => ctx.onOpenSourceLink?.(sourceId)}
    >
      {children}
    </button>
  )
}

const STABLE_MARKDOWN_COMPONENTS = {
  p: StableP,
  li: StableLi,
  ul: StableUl,
  ol: StableOl,
  strong: StableStrong,
  em: StableEm,
  hr: StableHr,
  code: InlineCode,
  thead: StableThead,
  tbody: StableTbody,
  tr: StableTr,
  td: StableTd,
  th: StableTh,
  table: StableTable,
  pre: StablePre,
  input: StableInput,
  img: StableImg,
  a: StableAnchor,
  blockquote: StableBlockquote,
  h1: StableH1,
  h2: StableH2,
  h3: StableH3,
  h4: StableH4,
  h5: StableH5,
  h6: StableH6,
} as unknown as Components

function mapsHaveSameMathTokens(
  a: ReadonlyMap<string, InlineMathToken>,
  b: ReadonlyMap<string, InlineMathToken>,
): boolean {
  if (a.size !== b.size) return false
  for (const [k, v] of a) {
    const bv = b.get(k)
    if (!bv || bv.expression !== v.expression || bv.displayMode !== v.displayMode) return false
  }
  return true
}

const MarkdownSegmentView = memo(function MarkdownSegmentView({
  markdown,
  streaming = false,
  matchTerms,
  sourceLine,
  citationRange,
  citations,
  citationDisplay = "inline",
  onOpenCitation,
  messageId,
  allowLocalNoteImages = false,
  onZoomLocalImage,
  onOpenSourceLink,
}: {
  markdown: string
  streaming?: boolean
  matchTerms?: readonly string[]
  sourceLine?: number
  citationRange?: MarkdownCitationRange
  citations?: ReadonlyMap<string, CitationSnapshot>
  citationDisplay?: CitationDisplayMode
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  messageId?: string
  allowLocalNoteImages?: boolean
  onZoomLocalImage?: (src: string, alt: string) => void
  onOpenSourceLink?: (sourceId: string) => void
}) {
  const extracted = useMemo(() => {
    const res = extractInlineMathPlaceholders(markdown)
    return { ...res, text: normalizeCjkEmphasis(res.text) }
  }, [markdown])

  // Keep tokens & tokenPattern reference stable when streaming plain text with no new math tokens
  const stableMathRef = useRef<{
    tokens: ReadonlyMap<string, InlineMathToken>
    tokenPattern: RegExp | null
  }>({ tokens: EMPTY_TOKENS_MAP, tokenPattern: null })

  if (
    !mapsHaveSameMathTokens(stableMathRef.current.tokens, extracted.tokens) ||
    (stableMathRef.current.tokenPattern === null) !== (extracted.tokenPattern === null)
  ) {
    stableMathRef.current = {
      tokens: extracted.tokens,
      tokenPattern: extracted.tokenPattern,
    }
  }
  const stableTokens = stableMathRef.current.tokens
  const stablePattern = stableMathRef.current.tokenPattern

  const compressed = useMemo(() => {
    if (sourceLine === undefined || !citationRange || !stablePattern) return []
    return [...extracted.text.matchAll(new RegExp(stablePattern.source, "g"))].flatMap((match) => {
      const extraLines = stableTokens.get(match[0])?.raw.split("\n").length ?? 1
      return extraLines > 1
        ? [{ end: match.index + match[0].length, extra: extraLines - 1 }]
        : []
    })
  }, [sourceLine, citationRange, stablePattern, stableTokens, extracted.text])

  const getCitationAttrs = useMemo(() => {
    if (sourceLine === undefined || !citationRange) {
      return NOOP_CITATION_ATTRS
    }
    return (node?: BlockNode) => {
      if (!node?.position) {
        return { "data-markdown-citation": undefined as "true" | undefined }
      }
      const absolute = (point: { line: number; offset?: number }) =>
        sourceLine -
        1 +
        point.line +
        compressed.reduce(
          (extra, token) => extra + (token.end <= (point.offset ?? 0) ? token.extra : 0),
          0,
        )
      return markdownCitationAttrs(
        citationRange,
        absolute(node.position.start),
        absolute(node.position.end),
      ) as { "data-markdown-citation": "true" | undefined }
    }
  }, [sourceLine, citationRange, compressed])

  const ctxValue = useMemo<MarkdownRenderCtxValue>(
    () => ({
      tokens: stableTokens,
      tokenPattern: stablePattern,
      matchTerms,
      citations,
      citationDisplay,
      onOpenCitation,
      messageId,
      streaming,
      allowLocalNoteImages,
      onZoomLocalImage,
      onOpenSourceLink,
      getCitationAttrs,
    }),
    [
      stableTokens,
      stablePattern,
      matchTerms,
      citations,
      citationDisplay,
      onOpenCitation,
      messageId,
      streaming,
      allowLocalNoteImages,
      onZoomLocalImage,
      onOpenSourceLink,
      getCitationAttrs,
    ],
  )

  const disallowedElements = useMemo(() => {
    if (!allowLocalNoteImages && !onOpenSourceLink) return BLOCKED_MARKDOWN_ELEMENTS
    return BLOCKED_MARKDOWN_ELEMENTS.filter((tag) => {
      if (tag === "img" && allowLocalNoteImages) return false
      if (tag === "a" && onOpenSourceLink) return false
      return true
    })
  }, [allowLocalNoteImages, onOpenSourceLink])

  // Use static mode only when citation line ranges require whole-segment AST positions.
  const streamdownMode = citationRange ? "static" : "streaming"

  return (
    <MarkdownRenderContext.Provider value={ctxValue}>
      <Streamdown
        mode={streamdownMode}
        className="sn-streamdown-content"
        isAnimating={streaming}
        parseIncompleteMarkdown={streaming}
        plugins={STREAMDOWN_PLUGINS}
        remarkPlugins={STREAMDOWN_REMARK_PLUGINS}
        rehypePlugins={EMPTY_REHYPE_PLUGINS}
        skipHtml
        disallowedElements={disallowedElements}
        unwrapDisallowed
        controls={false}
        linkSafety={{ enabled: false }}
        components={STABLE_MARKDOWN_COMPONENTS}
      >
        {extracted.text}
      </Streamdown>
    </MarkdownRenderContext.Provider>
  )
})

export interface MarkdownCitationRange {
  start: number
  end: number
}

function markdownCitationAttrs(
  range: MarkdownCitationRange | undefined,
  start: number,
  end: number,
) {
  return {
    "data-markdown-citation":
      range && start <= range.end && end >= range.start ? "true" : undefined,
  }
}

export interface SafeMarkdownContentProps {
  content: string
  className?: string
  streaming?: boolean
  matchTerms?: readonly string[]
  citationRange?: MarkdownCitationRange
  citations?: ReadonlyMap<string, CitationSnapshot>
  citationDisplay?: CitationDisplayMode
  onOpenCitation?: (snapshot: CitationSnapshot) => void
  messageId?: string
  allowLocalNoteImages?: boolean
  onOpenSourceLink?: (sourceId: string) => void
}

export const SafeMarkdownContent = memo(function SafeMarkdownContent({
  content,
  className = "sn-journal-message-markdown",
  streaming = false,
  matchTerms,
  citationRange,
  citations,
  citationDisplay = "inline",
  onOpenCitation,
  messageId,
  allowLocalNoteImages = false,
  onOpenSourceLink,
}: SafeMarkdownContentProps) {
  const safeContent = typeof content === "string" ? content : ""
  const [zoomedImg, setZoomedImg] = useState<{ src: string; alt: string } | null>(null)
  const segments = useMemo(() => splitMarkdownMathSegments(safeContent), [safeContent])
  const positioned = useMemo(() => {
    let line = 1
    return segments.map((seg) => {
      const start = line
      line += (seg.kind === "markdown" ? seg.value : seg.raw).split("\n").length
      return { seg, start, end: line - 1 }
    })
  }, [segments])

  return (
    <div className={`sn-rich-markdown ${className}`}>
      {positioned.map(({ seg, start, end }, idx) =>
        seg.kind === "display-math" ? (
          markdownCitationAttrs(citationRange, start, end)["data-markdown-citation"] ? (
            <div key={`math-${idx}`} data-markdown-citation="true">
              <MathWithCitations citations={citations} citationDisplay={citationDisplay} onOpenCitation={onOpenCitation} messageId={messageId} expression={seg.expression} raw={seg.raw} displayMode />
            </div>
          ) : (
            <MathWithCitations citations={citations} citationDisplay={citationDisplay} onOpenCitation={onOpenCitation} messageId={messageId} key={`math-${idx}`} expression={seg.expression} raw={seg.raw} displayMode />
          )
        ) : (
          <MarkdownSegmentView
            key={`md-${idx}`}
            markdown={seg.value}
            streaming={streaming && idx === positioned.length - 1}
            matchTerms={matchTerms}
            sourceLine={citationRange ? start : undefined}
            citationRange={citationRange}
            citations={citations}
            citationDisplay={citationDisplay}
            onOpenCitation={onOpenCitation}
            messageId={messageId}
            allowLocalNoteImages={allowLocalNoteImages}
            onZoomLocalImage={
              allowLocalNoteImages ? (src, alt) => setZoomedImg({ src, alt }) : undefined
            }
            onOpenSourceLink={onOpenSourceLink}
          />
        ),
      )}
      {zoomedImg &&
        typeof document !== "undefined" &&
        createPortal(
          <div
            className="sn-note-img-lightbox"
            role="dialog"
            aria-modal="true"
            aria-label={zoomedImg.alt}
            onClick={() => setZoomedImg(null)}
          >
            <WorkspaceImage src={zoomedImg.src} alt={zoomedImg.alt} className="sn-note-img-lightbox-pic" />
            <span className="sn-note-img-lightbox-caption">{zoomedImg.alt}（点击任意处关闭）</span>
          </div>,
          document.body,
        )}
    </div>
  )
})

export interface SafePlainMathContentProps {
  content: string
  as?: "div" | "blockquote" | "span"
  className?: string
  matchTerms?: readonly string[]
  citationDisplay?: CitationDisplayMode
  "data-excerpt-display"?: string
  "data-testid"?: string
}

/**
 * Render literal plain text (no Markdown or HTML interpretation) while safely rendering
 * KaTeX math expressions and falling back to raw text on parse failure.
 */
export const SafePlainMathContent = memo(function SafePlainMathContent({
  content,
  as = "div",
  className,
  matchTerms,
  citationDisplay = "inline",
  ...rest
}: SafePlainMathContentProps) {
  const safeContent = useMemo(() => {
    const raw = typeof content === "string" ? content : ""
    if (
      citationDisplay === "hidden" &&
      (raw.includes("[S") || raw.includes("[C") || raw.includes("【S") || raw.includes("【C"))
    ) {
      return raw.replace(HIDDEN_CITATION_STRIP_RE, "").replace(SPACE_BEFORE_CJK_PUNCT_RE, "$1")
    }
    return raw
  }, [content, citationDisplay])
  const segments = useMemo(() => splitPlainTextMath(safeContent), [safeContent])

  const rendered = segments.map((seg, idx) =>
    seg.kind === "text" ? (
      highlightEvidenceText(seg.value, matchTerms)
    ) : (
      <KatexMath
        key={`pm-${idx}`}
        expression={seg.expression}
        raw={seg.raw}
        displayMode={seg.displayMode}
        inlineContainer={true}
      />
    ),
  )

  if (as === "span") {
    return (
      <span className={className} {...rest}>
        {rendered}
      </span>
    )
  }
  if (as === "blockquote") {
    return (
      <blockquote className={className} {...rest}>
        {rendered}
      </blockquote>
    )
  }
  return (
    <div className={className} {...rest}>
      {rendered}
    </div>
  )
})
