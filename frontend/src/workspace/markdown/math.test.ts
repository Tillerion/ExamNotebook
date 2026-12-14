import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, test } from "vitest"
import {
  extractInlineMathPlaceholders,
  renderKatexHtml,
  SafeMarkdownContent,
  SafePlainMathContent,
  splitMarkdownMathSegments,
  splitPlainTextMath,
} from "./index"
import {
  normalizeLatexForKatex,
  promoteInlineLatexReadability,
} from "./SafeMarkdownContent"
import { MarkdownViewer } from "../sources/MarkdownViewer"
import {
  partitionOfflineAnswerParts,
  shouldRenderOfflineExcerptAsMarkdown,
} from "../journal/turnStream"
import type { AnswerPart, CitationSnapshot } from "../journal/types"

describe("mathParser block and inline extraction", () => {
  test("does not replace math inside indented code or fences in a quote or list", () => {
    const content = [
      "    $$x^2$$",
      "",
      "\t$$y^2$$",
      "",
      "> ~~~js",
      '> const value = "$z^2$"',
      "> ~~~",
      "",
      "- ~~~js",
      '  const value = "$w^2$"',
      "  ~~~",
      "",
      "still render $a^2$",
    ].join("\n")
    expect(splitMarkdownMathSegments(content)).toEqual([{ kind: "markdown", value: content }])
    const { text, tokens } = extractInlineMathPlaceholders(content)
    expect(text).toContain('"$z^2$"')
    expect(text).toContain('"$w^2$"')
    expect(Array.from(tokens.values()).map((token) => token.expression)).toEqual(["a^2"])
  })

  test("bounds lookahead for long escaped runs and unclosed expressions", () => {
    const malformed = "\\".repeat(128_000) + ("\n\\[unfinished\n").repeat(8_000)
    const start = performance.now()
    expect(splitMarkdownMathSegments(malformed)).toEqual([{ kind: "markdown", value: malformed }])
    expect(extractInlineMathPlaceholders(malformed).text).toBe(malformed)
    expect(performance.now() - start).toBeLessThan(2_000)
  }, 20_000)

  test("scans a long run of list markers without repeatedly revisiting the rest of the line", () => {
    const malformed = "- ".repeat(50_000) + "still render $a^2$"
    const start = performance.now()
    const result = extractInlineMathPlaceholders(malformed)
    expect(Array.from(result.tokens.values()).map((token) => token.expression)).toEqual(["a^2"])
    expect(performance.now() - start).toBeLessThan(2_000)
  }, 20_000)

  test("supports $...$, $$...$$, \\(...\\), \\[...\\], and aligned environments", () => {
    const sample = [
      "需求函数 $Q_d = 100 - 2P$ 与供给函数 \\(Q_s = 20 + 2P\\)。",
      "",
      "$$P^* = \\frac{a - c}{b + d}$$",
      "",
      "\\[",
      "\\begin{aligned}",
      "Q_d &= 100 - 2P \\\\",
      "Q_s &= 20 + 2P",
      "\\end{aligned}",
      "\\]",
      "",
      "\\begin{align*}",
      "MU_x / P_x &= MU_y / P_y \\\\",
      "P_x x + P_y y &= I",
      "\\end{align*}",
      "",
      "\\begin{cases}",
      "1, & x > 0 \\\\",
      "0, & x \\le 0",
      "\\end{cases}",
    ].join("\n")

    const segments = splitMarkdownMathSegments(sample)
    const mathBlocks = segments.filter((s) => s.kind === "display-math")
    expect(mathBlocks).toHaveLength(4)
    expect(mathBlocks[0]?.expression).toBe("P^* = \\frac{a - c}{b + d}")
    expect(mathBlocks[1]?.expression).toContain("\\begin{aligned}")
    expect(mathBlocks[2]?.expression).toContain("\\begin{align*}")
    expect(mathBlocks[3]?.expression).toContain("\\begin{cases}")

    const prose = segments.find((s) => s.kind === "markdown")
    expect(prose).toBeTruthy()
    const inline = extractInlineMathPlaceholders(prose!.value)
    const tokenList = Array.from(inline.tokens.values())
    expect(tokenList).toHaveLength(2)
    expect(tokenList[0]?.expression).toBe("Q_d = 100 - 2P")
    expect(tokenList[0]?.displayMode).toBe(false)
    expect(tokenList[1]?.expression).toBe("Q_s = 20 + 2P")
    expect(tokenList[1]?.displayMode).toBe(false)

    // Every extracted expression compiles cleanly with KaTeX
    for (const block of mathBlocks) {
      const rendered = renderKatexHtml(block.expression, true)
      expect(rendered.ok).toBe(true)
    }
    for (const tok of tokenList) {
      const rendered = renderKatexHtml(tok.expression, tok.displayMode)
      expect(rendered.ok).toBe(true)
    }
  })

  test("preserves underscores, asterisks, and backslashes in inline math before Markdown parses", () => {
    const md = "均衡条件为 $Q_d = Q_s$，带星号 $P^* \\cdot Q^*$，下标之和 $\\sum_{i=1}^{n} x_i$。"
    const html = renderToStaticMarkup(
      createElement(SafeMarkdownContent, { content: md }),
    )
    // Underscores and asterisks inside math must NOT become <em>
    expect(html).not.toContain("<em>")
    expect(html).toContain('data-math-mode="inline"')
    expect(html).toContain("$Q_d = Q_s$")
    expect(html).toContain("$P^* \\cdot Q^*$")
  })

  test("does NOT turn currency amounts into math while still rendering genuine adjacent formulas", () => {
    const currencyCases = [
      "成本为 $10，售价为 $20。",
      "价格从$10涨到$20，毛利$10。",
      "预算在 $50-$100 之间，预计支出 $12.50 或 $30.00。",
      "Cost is $100 and revenue is $250 per unit.",
      "单价 $100$ 不应变成公式，单个符号 $500 也不应变化。",
      "转义美元符号 \\$x\\$ 应按普通文本保留。",
    ]

    for (const text of currencyCases) {
      const extracted = extractInlineMathPlaceholders(text)
      expect(extracted.tokens.size, `should not match currency in: ${text}`).toBe(0)
    }

    // Currency + real formula on the same line (both spaced and unspaced Chinese)
    const mixedSpaced = "价格 $50，需求公式为 $Q_d = 100 - 2P$。"
    const resSpaced = extractInlineMathPlaceholders(mixedSpaced)
    expect(Array.from(resSpaced.tokens.values()).map((t) => t.expression)).toEqual([
      "Q_d = 100 - 2P",
    ])
    expect(resSpaced.text).toContain("价格 $50")

    const mixedUnspaced = "价格$50，其中$x$是数量，方程$2x + 3y = 6$。"
    const resUnspaced = extractInlineMathPlaceholders(mixedUnspaced)
    expect(
      Array.from(resUnspaced.tokens.values()).map((t) => t.expression),
    ).toEqual(["x", "2x + 3y = 6"])
    expect(resUnspaced.text).toContain("价格$50，其中")

    // Pure numeric inline LaTeX values (e.g. elasticity "$0.5$", slope "$-2$") MUST render
    // while explicit currency units ("$100 元$") or comma amounts ("$1,200$") stay literal.
    const numericMath =
      "在某一价格处，若需求价格弹性的绝对值为 $0.5$，斜率为 $-2$，临界值为 $1$，而 $100 元$ 与 $1,200$ 保持货币字面。"
    const resNumeric = extractInlineMathPlaceholders(numericMath)
    expect(
      Array.from(resNumeric.tokens.values()).map((t) => t.expression),
    ).toEqual(["0.5", "-2", "1"])
    expect(resNumeric.text).toContain("$100 元$")
    expect(resNumeric.text).toContain("$1,200$")
  })

  test("never turns fenced code blocks or inline code spans into math", () => {
    const md = [
      "行内代码 `$Q_d = 100 - 2P$` 与 `\\(x + y\\)` 和 `` `$$a=b$$` `` 保持字面。",
      "",
      "```latex",
      "$$P^* = \\frac{a-c}{b+d}$$",
      "\\begin{aligned}",
      "a &= b",
      "\\end{aligned}",
      "```",
      "",
      "~~~python",
      'price = "$10 + $20"',
      "~~~",
      "",
      "代码块之外的真实公式：$x^2 + y^2 = 1$。",
    ].join("\n")

    const segments = splitMarkdownMathSegments(md)
    expect(segments.filter((s) => s.kind === "display-math")).toHaveLength(0)

    const first = segments[0]
    expect(first?.kind).toBe("markdown")
    const inline = extractInlineMathPlaceholders(
      first?.kind === "markdown" ? first.value : "",
    )
    expect(
      Array.from(inline.tokens.values()).map((t) => t.expression),
    ).toEqual(["x^2 + y^2 = 1"])
  })

  test("handles unclosed delimiters safely as literal text and falls back raw on invalid KaTeX", () => {
    const unclosed = "未闭合 $$\nQ_d = 100\n\n未闭合 \\[x + 1\n\n未闭合 \\begin{aligned}\na &= 1"
    const segments = splitMarkdownMathSegments(unclosed)
    expect(segments.filter((s) => s.kind === "display-math")).toHaveLength(0)

    expect(renderKatexHtml("\\frac{1}{", false)).toEqual({ ok: false })
    expect(renderKatexHtml("Q_d = 需求量", true).ok).toBe(true)

    // KaTeX trust: false never emits clickable links, images, or scripts
    const hostile = renderKatexHtml("\\href{javascript:alert(1)}{click}", false)
    if (hostile.ok) {
      expect(hostile.html).not.toContain("<a ")
      expect(hostile.html).not.toContain("<img")
      expect(hostile.html).not.toContain("<script")
    }
  })

  test("SafePlainMathContent preserves literal text, headings, and HTML tags while extracting math", () => {
    const text =
      "# 非标题行\n<script>alert(1)</script>\n均衡公式 $Q_d = Q_s$，价格 $10 到 $20。\n$$P^* = 20$$"
    const parts = splitPlainTextMath(text)
    expect(parts.filter((p) => p.kind === "math").map((p) => p.expression)).toEqual([
      "Q_d = Q_s",
      "P^* = 20",
    ])

    const html = renderToStaticMarkup(
      createElement(SafePlainMathContent, { content: text }),
    )
    expect(html).not.toContain("<h1")
    expect(html).not.toContain("<script")
    expect(html).toContain("# 非标题行")
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;")
    expect(html).toContain("$10 到 $20")
    expect(html).toContain('data-math-mode="inline"')
    expect(html).toContain('data-math-mode="display"')
  })

  test("MarkdownViewer shares safe math rendering and still blocks raw HTML/img/a", () => {
    const html = renderToStaticMarkup(
      createElement(MarkdownViewer, {
        content:
          "# 消费者均衡\n\n边际替代率 \\(MRS_{xy} = \\frac{MU_x}{MU_y}\\)。\n\n![remote](https://example.invalid/a.png)\n<script>alert(1)</script>",
      }),
    )
    expect(html).toContain("sn-reader-markdown")
    expect(html).toContain('data-math-mode="inline"')
    expect(html).not.toContain("<img")
    expect(html).not.toContain("<script")
    expect(html).not.toContain("<a ")
  })

  test("renders math inside 4-space and 8-space nested bullets with inline $$ fractions, subscripts, and multiple formulas", () => {
    const nestedMd = [
      "- 消费者选择与需求弹性基础：$U(x_1, x_2)$ 与预算约束 $P_1 x_1 + P_2 x_2 = I$",
      "    - 价格弹性定义：点弹性为 $$E_d = \\frac{dQ_d}{dP} \\cdot \\frac{P}{Q_d}$$，弧弹性为 $$E_{arc} = \\frac{\\Delta Q}{\\Delta P} \\cdot \\frac{P_1 + P_2}{Q_1 + Q_2}$$，其中 $Q_d$ 为需求量。",
      "        - 交叉弹性与替代关系：$$E_{xy} = \\frac{\\Delta Q_x / Q_x}{\\Delta P_y / P_y}$$，若 $E_{xy} > 0$ 则 $x_1$ 与 $x_2$ 互为替代品，若 $E_{xy} < 0$ 则为互补品。",
      "        - 消费者均衡条件：边际替代率 $$MRS_{12} = \\frac{MU_1}{MU_2} = \\frac{P_1}{P_2}$$，且行内代码 `$Q_1 = Q_2$` 保持原样。",
      "    - 宽松列表中的嵌套独立公式：",
      "",
      "        $$P^* = \\frac{a - c}{b + d}$$",
      "",
      "        - 第三层续项仍保持列表结构，且包含 $a_1$ 与 $b_2$。",
      "",
      "        ```python",
      '        code_in_nested_list = "$not_math$"',
      "        ```",
      "",
      "            indented_code_in_nested_list = $$also_not_math$$",
      "",
      "普通段落后的顶层缩进代码块：",
      "",
      "    top_level_indented = $$still_code$$",
    ].join("\n")

    const segments = splitMarkdownMathSegments(nestedMd)
    // Nested list must not be shattered into orphaned indented segments
    expect(segments).toEqual([{ kind: "markdown", value: nestedMd }])

    const { text, tokens } = extractInlineMathPlaceholders(nestedMd)
    const exprs = Array.from(tokens.values()).map((t) => t.expression)

    // Top-level bullet
    expect(exprs).toContain("U(x_1, x_2)")
    expect(exprs).toContain("P_1 x_1 + P_2 x_2 = I")
    // 4-space nested bullet: two inline $$ fractions + single-dollar subscript
    expect(exprs).toContain("E_d = \\frac{dQ_d}{dP} \\cdot \\frac{P}{Q_d}")
    expect(exprs).toContain(
      "E_{arc} = \\frac{\\Delta Q}{\\Delta P} \\cdot \\frac{P_1 + P_2}{Q_1 + Q_2}",
    )
    expect(exprs).toContain("Q_d")
    // 8-space nested bullets: $$ fractions + multiple single-dollar subscripts/inequalities
    expect(exprs).toContain("E_{xy} = \\frac{\\Delta Q_x / Q_x}{\\Delta P_y / P_y}")
    expect(exprs).toContain("E_{xy} > 0")
    expect(exprs).toContain("x_1")
    expect(exprs).toContain("x_2")
    expect(exprs).toContain("E_{xy} < 0")
    expect(exprs).toContain("MRS_{12} = \\frac{MU_1}{MU_2} = \\frac{P_1}{P_2}")
    // Loose nested display math & sibling 8-space bullet
    expect(exprs).toContain("P^* = \\frac{a - c}{b + d}")
    expect(exprs).toContain("a_1")
    expect(exprs).toContain("b_2")

    // Inline code, fenced code in nested list, indented code in nested list, and top-level indented code stay untouched
    expect(text).toContain("`$Q_1 = Q_2$`")
    expect(text).toContain('"$not_math$"')
    expect(text).toContain("$$also_not_math$$")
    expect(text).toContain("$$still_code$$")
    expect(exprs).not.toContain("Q_1 = Q_2")
    expect(exprs).not.toContain("not_math")
    expect(exprs).not.toContain("also_not_math")
    expect(exprs).not.toContain("still_code")

    // Every extracted expression compiles cleanly with KaTeX
    for (const tok of tokens.values()) {
      expect(renderKatexHtml(tok.expression, tok.displayMode).ok).toBe(true)
    }

    // Rendered Markdown keeps nested <ul><li> structure (not turned into <pre><code>), no stray <em> from subscripts
    const html = renderToStaticMarkup(
      createElement(SafeMarkdownContent, { content: nestedMd }),
    )
    expect(html).not.toContain("<em>")
    expect(html).toContain('data-math-mode="display"')
    expect(html).toContain('data-math-mode="inline"')
    // Nested lists exist (at least 3 <ul> tags: top + 4-space + 8-space)
    expect((html.match(/<ul>/g) ?? []).length).toBeGreaterThanOrEqual(3)
    // Real code blocks remain <pre><code>
    expect(html).toContain("code_in_nested_list")
    expect(html).toContain("indented_code_in_nested_list = $$also_not_math$$")
    expect(html).toContain("top_level_indented = $$still_code$$")
  })

  test("preserves math in ordered list 4-space/8-space nested bullets and tab-indented nested lists", () => {
    const orderedAndTabMd = [
      "1. 一级编号要点：$x_0 = 1$",
      "    - 四空格子项：$$\\frac{x_1 + x_2}{2} = \\bar{x}$$ 与 $y_1$",
      "        - 八空格孙项：$z_1 + z_2 = z_3$",
      "",
      "- 制表符嵌套：",
      "\t- 一层 Tab：$$\\alpha_1 = \\frac{1}{n}$$",
      "\t\t- 二层 Tab：$\\beta_2 > 0$",
    ].join("\n")

    const { tokens } = extractInlineMathPlaceholders(orderedAndTabMd)
    const exprs = Array.from(tokens.values()).map((t) => t.expression)
    expect(exprs).toEqual([
      "x_0 = 1",
      "\\frac{x_1 + x_2}{2} = \\bar{x}",
      "y_1",
      "z_1 + z_2 = z_3",
      "\\alpha_1 = \\frac{1}{n}",
      "\\beta_2 > 0",
    ])
  })
})

describe("offline evidence partitioning and markdown source detection", () => {
  const makeCitation = (id: string, filename: string): CitationSnapshot => ({
    citation_id: id,
    source_id: `src-${id}`,
    source_version: 1,
    index_version: 1,
    filename,
    locator: { kind: "text", line_start: 1, line_end: 2 },
    excerpt: "摘录",
    origin: "course",
  })

  test("renders offline literal excerpts as safe Markdown only when all citations are Markdown files", () => {
    expect(
      shouldRenderOfflineExcerptAsMarkdown([makeCitation("S1", "讲义.md")]),
    ).toBe(true)
    expect(
      shouldRenderOfflineExcerptAsMarkdown([makeCitation("S1", "NOTES.MARKDOWN")]),
    ).toBe(true)
    expect(
      shouldRenderOfflineExcerptAsMarkdown([makeCitation("S1", "教材.pdf")]),
    ).toBe(false)
    expect(
      shouldRenderOfflineExcerptAsMarkdown([makeCitation("S1", "notes.txt")]),
    ).toBe(false)
    expect(
      shouldRenderOfflineExcerptAsMarkdown([
        makeCitation("S1", "讲义.md"),
        makeCitation("S2", "教材.pdf"),
      ]),
    ).toBe(false)
    expect(shouldRenderOfflineExcerptAsMarkdown([])).toBe(false)
  })

  test("partitions offline course parts to keep at most 3 open and collapse extras before trailing demo parts", () => {
    const parts: AnswerPart[] = [
      { origin: "course", markdown: "```text\n证据1\n```", citation_ids: ["S1"] },
      { origin: "course", markdown: "```text\n证据2\n```", citation_ids: ["S2"] },
      { origin: "course", markdown: "```text\n证据3\n```", citation_ids: ["S3"] },
      { origin: "course", markdown: "```text\n证据4\n```", citation_ids: ["S4"] },
      { origin: "course", markdown: "```text\n证据5\n```", citation_ids: ["S5"] },
      { origin: "demo", markdown: "离线演示说明", citation_ids: [] },
    ]

    const offline = partitionOfflineAnswerParts(parts, "offline")
    expect(offline.primary.map((e) => e.index)).toEqual([0, 1, 2])
    expect(offline.collapsedCourse.map((e) => e.index)).toEqual([3, 4])
    expect(offline.trailing.map((e) => e.index)).toEqual([5])

    // <= 3 course parts stay all open
    const shortOffline = partitionOfflineAnswerParts(parts.slice(0, 3), "offline")
    expect(shortOffline.primary.map((e) => e.index)).toEqual([0, 1, 2])
    expect(shortOffline.collapsedCourse).toEqual([])
    expect(shortOffline.trailing).toEqual([])

    // Responses provider is never collapsed
    const live = partitionOfflineAnswerParts(parts, "responses")
    expect(live.primary).toHaveLength(6)
    expect(live.collapsedCourse).toEqual([])
  })

  test("renders ER cardinality ratios ($1:1$, $1:n$, $m:n$, $2:3:5$) and compact numeric ranges ($1-7$) as KaTeX while preserving currency ($100)", () => {
    const text =
      "ER 联系基数分为 $1:1$、$1:n$、$m:n$ 与三元比 $2:3:5$，范围覆盖第 $1-7$ 章；教材售价 $100 或 $10-$20。"
    const extracted = extractInlineMathPlaceholders(text)
    expect(Array.from(extracted.tokens.values()).map((t) => t.expression)).toEqual([
      "1:1",
      "1:n",
      "m:n",
      "2:3:5",
      "1-7",
    ])
    expect(extracted.text).toContain("售价 $100")

    expect(renderKatexHtml("1:1", false).ok).toBe(true)
    expect(renderKatexHtml("1:n", false).ok).toBe(true)
    expect(renderKatexHtml("1-7", false).ok).toBe(true)

    const html = renderToStaticMarkup(createElement(SafeMarkdownContent, { content: text }))
    expect(html).toContain('data-math-mode="inline">$1:1$</span>')
    expect(html).toContain('data-math-mode="inline">$1:n$</span>')
    expect(html).toContain("教材售价 $100")
  })

  test("normalizes smart quotes, full-width punctuation, and unicode math ops inside KaTeX while preserving security", () => {
    expect(normalizeLatexForKatex("\\alpha \\sim \\alpha‘")).toBe("\\alpha \\sim \\alpha'")
    expect(normalizeLatexForKatex("\\alpha’")).toBe("\\alpha'")
    expect(renderKatexHtml("\\alpha \\sim \\alpha‘", false).ok).toBe(true)
    expect(renderKatexHtml("\\alpha’", false).ok).toBe(true)
    expect(renderKatexHtml("x^k （k ≥ 2）", false).ok).toBe(true)
    expect(renderKatexHtml("a − b ≤ c × d", false).ok).toBe(true)
    // Preserve Chinese prose inside \text{}
    expect(normalizeLatexForKatex("\\text{（若存在）} + x ≥ 0")).toContain("\\text{（若存在）}")
    // Still fails cleanly on truly broken syntax and keeps trust:false
    expect(renderKatexHtml("\\frac{1}{", false)).toEqual({ ok: false })
    const hostile = renderKatexHtml("\\href{javascript:alert(1)}{click}", false)
    if (hostile.ok) {
      expect(hostile.html).not.toContain("<a ")
    }
  })

  test("renders comma-space separated numeric sample lists ($6, 8, 4, 5, 12$) as KaTeX while preserving $1,200 currency", () => {
    const text = "样本数据 $6, 8, 4, 5, 12$ 排序后为 $4, 5, 6, 8, 12$，价格仍为 $1,200$。"
    const extracted = extractInlineMathPlaceholders(text)
    expect(Array.from(extracted.tokens.values()).map((t) => t.expression)).toEqual([
      "6, 8, 4, 5, 12",
      "4, 5, 6, 8, 12",
    ])
    expect(extracted.text).toContain("$1,200$")
  })

  test("promotes top-level inline \\frac to \\dfrac for readability without touching scripts, nested fractions, or \\tfrac", () => {
    expect(
      promoteInlineLatexReadability("\\frac{1}{x} + \\frac{2}{y} \\ge \\frac{(1+\\sqrt{2})^2}{x+y}"),
    ).toBe("\\dfrac{1}{x} + \\dfrac{2}{y} \\ge \\dfrac{(1+\\sqrt{2})^2}{x+y}")
    // Preserves scripts, nested fractions, and explicit \tfrac
    expect(promoteInlineLatexReadability("e^{\\frac{1}{2}} + \\tfrac{3}{4}")).toBe(
      "e^{\\frac{1}{2}} + \\tfrac{3}{4}",
    )
    expect(promoteInlineLatexReadability("\\frac{\\frac{1}{x}}{y}")).toBe(
      "\\dfrac{\\frac{1}{x}}{y}",
    )
    expect(renderKatexHtml("\\frac{1}{2x} = \\frac{1}{y}", false).ok).toBe(true)
  })
})
