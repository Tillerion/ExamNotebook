import { describe, expect, it } from "vitest"
import { SafeMarkdownContent } from "./SafeMarkdownContent"
import {
  CODE_PALETTE_LANGUAGES,
  CODE_PALETTE_THEMES,
  FUNCTIONAL_LANGUAGES,
  detectCourseCodeLanguage,
} from "./codePaletteCatalog"
import {
  DEFAULT_CODE_PALETTE_SETTINGS,
  resolveCodePalette,
} from "./codePaletteContext"
import { detectInlineProseCodeRanges } from "./codePaletteProse"
import { getCachedShikiResult, highlightCodeWithPalette } from "./shikiHighlighter"
import { hasV4RichBlocks } from "../journal/v4/streamSegmenter"
import { splitExamWebBlocks } from "../forge/forgeTextFormat"
import {
  buildChapterMindMapSvg,
  buildHeatmapSvg,
  buildPrerequisiteGraphSvg,
  resolveExportTheme,
} from "../studio/conceptGraphExport"
import { renderToStaticMarkup } from "react-dom/server"
import { resolveIntentQuizCounts } from "../forge/forgeLaunchIntent"
import { distillTurnForTarget } from "../journal/rich/conversationExport"
import { parseHistoryMessageContent } from "../journal/turnStream"
import { RichMarkdownDocument } from "../journal/v4/RichMarkdownDocument"
import { PRIORITY_TIER_META, RADAR_STATE_META, RADAR_STATE_ORDER } from "../studio/ConceptGraphCanvas"
import type { ConceptNode } from "../studio/learningProfileApi"

describe("Quality Hardening Waves 1-2 frontend regressions", () => {
  it("keeps the printed question number when Markdown is rendered in separate blocks", () => {
    const html = renderToStaticMarkup(<SafeMarkdownContent content={"2. 切片长度？\n\nA. 1\n\n3. SQL 计数？"} />)
    expect(html).toMatch(/<ol[^>]*start="2"/)
    expect(html).toMatch(/<ol[^>]*start="3"/)
  })

  it("detects programming course languages conservatively and resolves per-course rules", () => {
    expect(CODE_PALETTE_LANGUAGES.length).toBeGreaterThanOrEqual(24)
    expect(CODE_PALETTE_THEMES.length).toBe(10)
    expect(FUNCTIONAL_LANGUAGES.has("mermaid")).toBe(true)
    expect(FUNCTIONAL_LANGUAGES.has("chart")).toBe(true)
    expect(FUNCTIONAL_LANGUAGES.has("spec")).toBe(true)
    expect(FUNCTIONAL_LANGUAGES.has("widget")).toBe(true)

    expect(detectCourseCodeLanguage("大数据分析语言Python")).toBe("python")
    expect(detectCourseCodeLanguage("数据库系统概论")).toBe("sql")
    expect(detectCourseCodeLanguage("高等数学")).toBeNull()
    expect(detectCourseCodeLanguage("微观经济学")).toBeNull()

    const autoPy = resolveCodePalette(
      DEFAULT_CODE_PALETTE_SETTINGS,
      "nb-py",
      "大数据分析语言Python",
      false,
    )
    expect(autoPy.courseLanguage).toBe("python")
    expect(autoPy.themeId).toBe("github-light")
    expect(autoPy.inlineBackground).toBe("surface")

    const autoDark = resolveCodePalette(
      DEFAULT_CODE_PALETTE_SETTINGS,
      "nb-py",
      "大数据分析语言Python",
      true,
    )
    expect(autoDark.themeId).toBe("one-dark-pro")

    // Explicit course disable overrides auto-detect
    const disabledPy = resolveCodePalette(
      {
        ...DEFAULT_CODE_PALETTE_SETTINGS,
        course_rules: {
          "nb-py": {
            enabled: false,
            language: "none",
            existing_code_policy: "keep",
            inline_enabled: true,
            prose_inline_enabled: false,
          },
        },
      },
      "nb-py",
      "大数据分析语言Python",
      false,
    )
    expect(disabledPy.courseLanguage).toBeNull()
  })

  it("highlights code via pure-JS Shiki with selectable themes and LRU caching", async () => {
    const res1 = await highlightCodeWithPalette("def f(x): return x + 1", "python", "one-dark-pro")
    expect(res1.lines.length).toBe(1)
    expect(res1.lines[0].length).toBeGreaterThan(3)
    expect(res1.themeId).toBe("one-dark-pro")
    expect(res1.themeDark).toBe(true)

    const cached = getCachedShikiResult("def f(x): return x + 1", "python", "one-dark-pro")
    expect(cached).not.toBeNull()
    expect(cached?.themeId).toBe("one-dark-pro")
  })

  it("conservatively detects unquoted exercise code expressions without misclassifying Chinese prose", () => {
    const pyRanges = detectInlineProseCodeRanges(
      "请比较 df.loc[0:3] 与 print(len(items)) 的输出差异。",
      "python",
    )
    expect(pyRanges.length).toBe(2)
    expect("请比较 df.loc[0:3] 与 print(len(items)) 的输出差异。".slice(pyRanges[0].from, pyRanges[0].to)).toBe("df.loc[0:3]")
    expect("请比较 df.loc[0:3] 与 print(len(items)) 的输出差异。".slice(pyRanges[1].from, pyRanges[1].to)).toBe("print(len(items))")

    const normalProse = detectInlineProseCodeRanges("本课程讲解基础概念和实验分析步骤。", "python")
    expect(normalProse).toEqual([])
  })

  it("detects v4 rich fences for Notes and Markdown source viewer unification", () => {
    expect(hasV4RichBlocks('正文\n```chart\n{"chartType":"bar"}\n```')).toBe(true)
    expect(hasV4RichBlocks('正文\n```spec\n{"op":"add"}\n```')).toBe(true)
    expect(hasV4RichBlocks("正文\n```widget\n<div>hi</div>\n```")).toBe(true)
    expect(hasV4RichBlocks("正文\n```python\nprint(1)\n```")).toBe(false)
  })

  it("inserts an explicit answer_key_break before trailing answer sections in Web exam view", () => {
    const md = "## 一、选择题\n\n1. 题目\n\n---\n\n## 参考答案与解析\n\n1. 答案：A"
    const blocks = splitExamWebBlocks(md, "off")
    expect(blocks.some((b) => b.kind === "answer_key_break")).toBe(true)
    const firstMd = blocks[0]
    expect(firstMd.kind).toBe("markdown")
    if (firstMd.kind === "markdown") {
      expect(firstMd.content).not.toContain("---")
    }
  })

  it("generates standalone pure-SVG exports (zero foreignObject) for all 3 concept graph modes", () => {
    const sampleNode: ConceptNode = {
      id: "n1",
      notebook_id: "nb1",
      title: "切片与步长",
      chapter_label: "第3章 序列结构",
      chapter_order: 3,
      node_type: "concept",
      summary: "序列切片语法",
      applicability_notes: "",
      priority_tier: "red",
      effective_priority_tier: "red",
      exam_weight: 0.9,
      aliases: [],
      source_refs: [],
      status: "active",
      self_assessment: "unknown",
      mastery_score: 0.4,
      attempt_count: 1,
      mistake_count: 1,
      due_flashcard_count: 0,
      active_blind_spots: [],
      is_capped: false,
      radar_state: "gap",
      radar_evidence: "1 道错题",
      prerequisite_ids: [],
      contrast_ids: [],
      extends_ids: [],
      sort_order: 1,
      created_at: "2026-12-08T00:00:00Z",
      updated_at: "2026-12-08T00:00:00Z",
    }
    const theme = resolveExportTheme(null)
    const gSvg = buildPrerequisiteGraphSvg({
      notebookTitle: "Python",
      items: [{ node: sampleNode, x: 28, y: 36, col: 0 }],
      byId: new Map([["n1", { node: sampleNode, x: 28, y: 36, col: 0 }]]),
      edges: [],
      width: 400,
      height: 220,
      colCount: 1,
      nodeW: 196,
      nodeH: 78,
      padX: 28,
      colGap: 248,
      nodeTypeShort: { memory: "记忆", concept: "概念", procedure: "解题", design: "综合" },
      radarMeta: RADAR_STATE_META,
      priorityMeta: PRIORITY_TIER_META,
      theme,
    })
    expect(gSvg).toContain("<svg ")
    expect(gSvg).toContain("切片与步长")
    expect(gSvg).not.toContain("foreignObject")

    const mmSvg = buildChapterMindMapSvg({
      notebookTitle: "Python",
      root: { x: 24, y: 40, w: 152, h: 44 },
      chapters: [
        {
          key: "3-ch",
          label: "第3章 序列结构",
          x: 234,
          y: 40,
          w: 166,
          h: 38,
          leaves: [{ node: sampleNode, x: 458, y: 40, w: 208, h: 44 }],
        },
      ],
      width: 700,
      height: 220,
      radarMeta: RADAR_STATE_META,
      priorityMeta: PRIORITY_TIER_META,
      theme,
    })
    expect(mmSvg).toContain("章节思维导图")
    expect(mmSvg).not.toContain("foreignObject")

    const hmSvg = buildHeatmapSvg({
      notebookTitle: "Python",
      chapters: [{ order: 3, label: "第3章 序列结构", nodes: [sampleNode] }],
      counts: { gap: 1, fuzzy: 0, untested: 0, self_known: 0, verified: 0 },
      radarOrder: RADAR_STATE_ORDER,
      radarMeta: RADAR_STATE_META,
      priorityMeta: PRIORITY_TIER_META,
      theme,
    })
    expect(hmSvg).toContain("章节排雷热力表")
    expect(hmSvg).not.toContain("foreignObject")
  })

  it("RichMarkdownDocument binds sn-reader-markdown to the outer V4 wrapper so charts stay inside the prose column", () => {
    const md = [
      "## 四维评分",
      "",
      "```chart",
      '{"title":"数据结构对比","chartType":"bar","categories":["列表","字典"],"series":[{"name":"查找","values":[6,10]}]}',
      "```",
    ].join("\n")
    const html = renderToStaticMarkup(
      <RichMarkdownDocument content={md} className="sn-reader-markdown" />,
    )
    expect(html).toContain('class="sn-v4-message sn-reader-markdown"')
    expect(html).toContain('class="sn-v4-spec-wrap"')
  })

  it("resolveIntentQuizCounts scales 5-question targeted quiz proportionally while respecting user type mix", () => {
    // Single-choice-only user preference (10 -> 5)
    expect(
      resolveIntentQuizCounts(
        { single_choice: 10, multiple_choice: 0, true_false: 0, fill_blank: 0 },
        { quizTotalCount: 5 },
      ),
    ).toEqual({ single_choice: 5, multiple_choice: 0, true_false: 0, fill_blank: 0 })

    // Mixed default preference (4/2/2/2 -> 2/1/1/1 = 5)
    expect(
      resolveIntentQuizCounts(
        { single_choice: 4, multiple_choice: 2, true_false: 2, fill_blank: 2 },
        { quizTotalCount: 5 },
      ),
    ).toEqual({ single_choice: 2, multiple_choice: 1, true_false: 1, fill_blank: 1 })

    // Explicit per-type override
    expect(
      resolveIntentQuizCounts(
        { single_choice: 10, multiple_choice: 0, true_false: 0, fill_blank: 0 },
        { quizCounts: { single_choice: 3, true_false: 2 } },
      ),
    ).toEqual({ single_choice: 3, multiple_choice: 0, true_false: 2, fill_blank: 0 })

    // No count specified -> returns null so global defaults stay untouched
    expect(
      resolveIntentQuizCounts(
        { single_choice: 10, multiple_choice: 0, true_false: 0, fill_blank: 0 },
        {},
      ),
    ).toBeNull()
  })

  it("exported Concept Graph SVGs contain strictly valid XML attributes (no escaped quote corruption)", () => {
    const sampleNode: ConceptNode = {
      id: "n-xml",
      notebook_id: "nb1",
      title: "A & B 切片",
      chapter_label: "第4章 pandas",
      chapter_order: 4,
      node_type: "procedure",
      summary: "groupby + agg",
      applicability_notes: "",
      priority_tier: "red",
      effective_priority_tier: "red",
      exam_weight: 0.8,
      aliases: [],
      source_refs: [],
      status: "active",
      self_assessment: "unknown",
      mastery_score: 0.6,
      attempt_count: 1,
      mistake_count: 0,
      due_flashcard_count: 0,
      active_blind_spots: [],
      is_capped: false,
      radar_state: "untested",
      radar_evidence: "",
      prerequisite_ids: [],
      contrast_ids: [],
      extends_ids: [],
      sort_order: 1,
      created_at: "2026-12-08T00:00:00Z",
      updated_at: "2026-12-08T00:00:00Z",
    }
    const theme = resolveExportTheme(null)
    const svgs = [
      buildPrerequisiteGraphSvg({
        notebookTitle: "Python",
        items: [{ node: sampleNode, x: 28, y: 36, col: 0 }],
        byId: new Map([["n-xml", { node: sampleNode, x: 28, y: 36, col: 0 }]]),
        edges: [],
        width: 400,
        height: 220,
        colCount: 1,
        nodeW: 196,
        nodeH: 78,
        padX: 28,
        colGap: 248,
        nodeTypeShort: { memory: "记忆", concept: "概念", procedure: "解题", design: "综合" },
        radarMeta: RADAR_STATE_META,
        priorityMeta: PRIORITY_TIER_META,
        theme,
      }),
      buildChapterMindMapSvg({
        notebookTitle: "Python",
        root: { x: 24, y: 40, w: 152, h: 44 },
        chapters: [
          {
            key: "4-ch",
            label: "第4章 pandas",
            x: 234,
            y: 40,
            w: 166,
            h: 38,
            leaves: [{ node: sampleNode, x: 458, y: 40, w: 208, h: 44 }],
          },
        ],
        width: 700,
        height: 220,
        radarMeta: RADAR_STATE_META,
        priorityMeta: PRIORITY_TIER_META,
        theme,
      }),
      buildHeatmapSvg({
        notebookTitle: "Python",
        chapters: [{ order: 4, label: "第4章 pandas", nodes: [sampleNode] }],
        counts: { gap: 0, fuzzy: 0, untested: 1, self_known: 0, verified: 0 },
        radarOrder: RADAR_STATE_ORDER,
        radarMeta: RADAR_STATE_META,
        priorityMeta: PRIORITY_TIER_META,
        theme,
      }),
    ]
    for (const svg of svgs) {
      // Must NEVER contain JS-escaped quotes inside XML attributes (breaks DOMParser & PNG download)
      expect(svg).not.toContain('\\"')
      expect(svg).toContain("font-family=")
      expect(svg).toContain("&amp;")
    }
  })

  it("distillTurnForTarget(target='note') preserves mermaid and chart blocks verbatim from V4 raw_text", async () => {
    const rawV4 = [
      "下面用流程图和柱状图对比：",
      "",
      "```mermaid",
      "graph TD",
      "  A[列表] --> B[切片]",
      "```",
      "",
      "```chart",
      '{"title":"评分","chartType":"bar","categories":["列表","元组"],"series":[{"name":"灵活度","values":[9,6]}]}',
      "```",
    ].join("\n")

    const result = await distillTurnForTarget(
      {
        turnIndex: 1,
        userMessageId: "u1",
        assistantMessageId: "a1",
        userQuestion: "帮我对比列表和元组",
        attachments: [],
        citations: [],
        parsed: {
          kind: "v4",
          answer: {
            schema_version: 4,
            mode: "sources_only",
            provider: "hub",
            raw_text: rawV4,
            parts: [{ kind: "markdown", id: "m1", content: rawV4 }],
            citations: [],
          },
          parts: [{ kind: "markdown", id: "m1", content: rawV4, streaming: false }],
        },
        summaryTitle: "对比列表和元组",
        hasVisuals: true,
        hasWidgets: false,
      },
      { target: "note" },
    )
    expect(result.answerMarkdown).toContain("```mermaid")
    expect(result.answerMarkdown).toContain("```chart")
    expect(result.answerMarkdown).toContain("graph TD")
  })

  it("parseHistoryMessageContent preserves structured truncated and finish_reason flags on V4 answers", () => {
    const payload = {
      schema_version: 4,
      mode: "free",
      provider: "hub",
      raw_text: "半截内容",
      parts: [{ id: "md-0", kind: "markdown", content: "半截内容" }],
      citations: [],
      truncated: true,
      finish_reason: "length",
    }
    const parsed = parseHistoryMessageContent(payload)
    expect(parsed.kind).toBe("v4")
    if (parsed.kind === "v4") {
      expect(parsed.answer.truncated).toBe(true)
      expect(parsed.answer.finish_reason).toBe("length")
    }
  })
})
