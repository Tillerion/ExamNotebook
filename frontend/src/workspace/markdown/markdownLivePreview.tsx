import { syntaxTree } from "@codemirror/language"
import { StateField, type EditorState, type Range } from "@codemirror/state"
import { Decoration, EditorView, WidgetType, type DecorationSet } from "@codemirror/view"
import { createRoot, type Root } from "react-dom/client"
import { renderKatexHtml, SafeMarkdownContent } from "./SafeMarkdownContent"
import { scanInlineMath } from "./mathParser"

type Candidate = {
  from: number
  to: number
  decoration: Range<Decoration>
  revealOnSelection?: boolean
}

function editAt(view: EditorView, dom: HTMLElement, from: number) {
  const edit = () => {
    view.dispatch({ selection: { anchor: from } })
    view.focus()
  }
  dom.addEventListener("mousedown", (event) => {
    if (event.button !== 0 || (event.target instanceof Element && event.target.closest("button"))) return
    event.preventDefault()
    edit()
  })
  dom.addEventListener("keydown", (event) => {
    if (event.target !== dom || event.key !== "Enter") return
    event.preventDefault()
    edit()
  })
}

class FormattedMarkdownBlock extends WidgetType {
  private root?: Root
  constructor(readonly source: string, readonly from: number) { super() }

  eq(other: FormattedMarkdownBlock) { return other.source === this.source && other.from === this.from }

  toDOM(view: EditorView) {
    const dom = document.createElement("div")
    dom.className = "sn-cm-rendered-block"
    dom.title = "点按以编辑此块"
    dom.tabIndex = 0
    dom.setAttribute("aria-label", "排版预览。按 Enter 编辑")
    this.root = createRoot(dom)
    this.root.render(<SafeMarkdownContent content={this.source} className="sn-cm-preview-markdown" />)
    editAt(view, dom, this.from)
    return dom
  }

  destroy() {
    const root = this.root
    this.root = undefined
    queueMicrotask(() => root?.unmount())
  }
}

class FormulaWidget extends WidgetType {
  constructor(readonly html: string, readonly from: number) { super() }
  eq(other: FormulaWidget) { return other.html === this.html && other.from === this.from }
  toDOM(view: EditorView) {
    const dom = document.createElement("span")
    dom.className = "sn-cm-rendered-formula"
    dom.title = "点按以编辑公式"
    // Only successful KaTeX output with trust disabled is used here.
    dom.innerHTML = this.html
    editAt(view, dom, this.from)
    return dom
  }
}

class BulletWidget extends WidgetType {
  toDOM() {
    const dom = document.createElement("span")
    dom.className = "sn-cm-bullet"
    dom.textContent = "•"
    return dom
  }
}

const emphasisClasses: Record<string, string> = {
  Emphasis: "sn-cm-emphasis", StrongEmphasis: "sn-cm-strong",
  Strikethrough: "sn-cm-strike", InlineCode: "sn-cm-inline-code",
}
const emphasisMarkers = new Set(["EmphasisMark", "StrikethroughMark", "CodeMark"])

function collect(state: EditorState): Candidate[] {
  const entries: Candidate[] = []
  const blocks: Array<{ from: number; to: number }> = []
  const math: Array<{ from: number; to: number }> = []
  const replace = (from: number, to: number, revealFrom: number, revealTo: number, widget?: WidgetType, block = false) => {
    entries.push({ from: revealFrom, to: revealTo, decoration: Decoration.replace({ widget, block }).range(from, to), revealOnSelection: true })
  }
  const block = (from: number, to: number) => {
    const first = state.doc.lineAt(from)
    const last = state.doc.lineAt(to)
    if (state.sliceDoc(first.from, from).trim() || state.sliceDoc(to, last.to).trim()) return false
    blocks.push({ from: first.from, to: last.to })
    replace(first.from, last.to, first.from, last.to,
      new FormattedMarkdownBlock(state.sliceDoc(first.from, last.to), first.from), true)
    return true
  }

  const tree = syntaxTree(state)
  tree.iterate({ enter(node) {
    if ((node.name === "Table" || node.name === "FencedCode") && block(node.from, node.to)) return false
  } })
  scanInlineMath(state.doc.toString(), (formula) => {
    if (blocks.some(({ from, to }) => formula.start < to && formula.end > from)) return
    const from = formula.start
    const to = formula.end
    const rendered = renderKatexHtml(formula.expression, formula.displayMode)
    if (!rendered.ok) return
    if (formula.raw.includes("\n")) {
      if (!block(from, to)) return
    } else if (!(formula.displayMode && block(from, to))) {
      replace(from, to, from, to, new FormulaWidget(rendered.html, from))
    }
    math.push({ from, to })
  })
  blocks.sort((a, b) => a.from - b.from)
  let blockIndex = 0
  let mathIndex = 0
  tree.iterate({ enter(node) {
    while (blocks[blockIndex] && blocks[blockIndex].to < node.from) blockIndex++
    if (blocks[blockIndex] && node.from >= blocks[blockIndex].from && node.to <= blocks[blockIndex].to) return false
    while (math[mathIndex] && math[mathIndex].to <= node.from) mathIndex++
    const inFormula = math[mathIndex] && node.from >= math[mathIndex].from && node.to <= math[mathIndex].to
    if (inFormula || node.from === node.to) return false
    const heading = /^(?:ATX|Setext)Heading([1-6])$/.exec(node.name)
    if (heading) {
      const line = state.doc.lineAt(node.from)
      entries.push({
        from: node.from, to: node.to,
        decoration: Decoration.line({ class: `sn-cm-heading sn-cm-heading-${heading[1]}` }).range(line.from),
      })
      for (const marker of node.node.getChildren("HeaderMark")) {
        const end = marker.from === node.from
          ? marker.to + (/^[ \t]*/.exec(state.sliceDoc(marker.to, line.to))?.[0].length ?? 0)
          : marker.to
        replace(marker.from, end, node.from, node.to)
      }
    }
    const inlineClass = emphasisClasses[node.name]
    if (inlineClass) {
      entries.push({ from: node.from, to: node.to, decoration: Decoration.mark({ class: inlineClass }).range(node.from, node.to) })
      for (let child = node.node.firstChild; child; child = child.nextSibling) {
        if (emphasisMarkers.has(child.name)) replace(child.from, child.to, node.from, node.to)
      }
    }
    if (node.name === "ListMark" && /^[-+*]$/.test(state.sliceDoc(node.from, node.to))) {
      const line = state.doc.lineAt(node.from)
      replace(node.from, node.to, line.from, line.to, new BulletWidget())
    }
    if (node.name === "QuoteMark") {
      const line = state.doc.lineAt(node.from)
      entries.push({ from: line.from, to: line.to, decoration: Decoration.line({ class: "sn-cm-quote" }).range(line.from) })
      replace(node.from, node.to, line.from, line.to)
    }
  } })
  return entries
}

function draw(state: EditorState, entries: Candidate[]) {
  return Decoration.set(entries
    .filter((item) => !item.revealOnSelection || !state.selection.ranges.some((range) => range.from <= item.to && range.to >= item.from))
    .map((item) => item.decoration), true)
}

export const markdownLivePreview = StateField.define<{ entries: Candidate[]; decorations: DecorationSet }>({
  create(state) {
    const entries = collect(state)
    return { entries, decorations: draw(state, entries) }
  },
  update(previous, transaction) {
    const state = transaction.state
    const needsParse = transaction.docChanged || syntaxTree(transaction.startState) !== syntaxTree(state)
    if (!needsParse && !transaction.selection) return previous
    const entries = needsParse ? collect(state) : previous.entries
    return { entries, decorations: draw(state, entries) }
  },
  provide: (field) => EditorView.decorations.from(field, (preview) => preview.decorations),
})
