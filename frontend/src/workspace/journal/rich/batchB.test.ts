import { describe, expect, it } from "vitest"
import { tokenizeCodeLine } from "../../markdown/CodeBlockView"
import { parseHistoryMessageContent } from "../turnStream"
import { formatReasoningEffortLabel } from "./ModelSelectorBar"
import { parseAnswerContentV3 } from "./parseRichReply"
import { serializeV3ToMarkdown } from "./RichReplyV3View"

describe("Batch B rich reply v3 parsing, degradation, and helpers", () => {
  it("parses ordered v3 blocks and preserves model/reasoning metadata", () => {
    const raw = {
      schema_version: 3,
      mode: "mixed",
      provider: "responses",
      model: "gpt-6.2-sol",
      reasoning_effort: "high",
      usage: { input_tokens: 210, output_tokens: 180 },
      blocks: [
        {
          kind: "markdown",
          origin: "course",
          basis: "course_excerpt",
          markdown: "均衡价格满足 $Q_d = Q_s$。",
          citation_ids: ["S1"],
        },
        {
          kind: "diagram",
          diagram_type: "flowchart",
          title: "价格传导",
          data_origin: "course",
          citation_ids: ["S1"],
          caption: "传导流程",
          direction: "LR",
          nodes: [
            { id: "a", label: "需求增加", sublabel: "D 右移", tone: "accent" },
            { id: "b", label: "均衡上升", sublabel: "P*, Q* 上升", tone: "highlight" },
          ],
          edges: [{ from_id: "a", to_id: "b", label: "超额需求", style: "solid" }],
          x_label: "",
          y_label: "",
          curves: [],
          shaded_regions: [],
          annotations: [],
        },
        {
          kind: "metric_cards",
          title: "关键数值",
          data_origin: "derived",
          citation_ids: ["S1"],
          cards: [
            { label: "均衡价格", value: "30", unit: "元", delta: "+5", trend: "up", note: "" },
          ],
          linked_chart_title: "价格对照",
          caption: "",
        },
        {
          kind: "chart",
          chart_type: "stacked_bar",
          title: "价格对照",
          data_origin: "example",
          citation_ids: [],
          x_label: "阶段",
          y_label: "销量",
          y_unit: "件",
          categories: ["期初", "期末"],
          series: [
            { name: "需求", values: [30, 40] },
            { name: "供给", values: [30, 40] },
          ],
          annotations: [{ category_index: 1, value: 40, label: "新均衡" }],
          caption: "堆叠示例",
        },
      ],
      citations: [
        {
          citation_id: "S1",
          source_id: "src-1",
          source_version: 1,
          index_version: 1,
          filename: "经济学讲义.md",
          locator: { kind: "text", line_start: 1, line_end: 3 },
          excerpt: "均衡价格由供需相等决定。",
          origin: "course",
        },
      ],
    }

    const parsed = parseHistoryMessageContent(raw)
    expect(parsed.kind).toBe("v3")
    if (parsed.kind !== "v3") return
    expect(parsed.answer.model).toBe("gpt-6.2-sol")
    expect(parsed.answer.reasoning_effort).toBe("high")
    expect(parsed.answer.blocks.map((b) => b.kind)).toEqual([
      "markdown",
      "diagram",
      "metric_cards",
      "chart",
    ])

    const md = serializeV3ToMarkdown(parsed.answer)
    expect(md).toContain("均衡价格满足 $Q_d = Q_s$。")
    expect(md).toContain("### 关键数值")
    expect(md).toContain("### 价格对照")
    expect(md).toContain("[S1] 经济学讲义.md")
  })

  it("degrades an invalid or unknown v3 block in isolation without losing valid siblings", () => {
    const parsed = parseAnswerContentV3(
      {
        schema_version: 3,
        mode: "free",
        provider: "responses",
        blocks: [
          {
            kind: "markdown",
            origin: "general",
            markdown: "第一段正常讲解。",
            citation_ids: [],
          },
          {
            kind: "future_widget",
            foo: "bar",
          },
          {
            kind: "chart",
            chart_type: "bar",
            title: "残缺图表",
            data_origin: "example",
            categories: ["只有一项"],
            series: [],
          },
          {
            kind: "markdown",
            origin: "general",
            markdown: "最后一段总结仍可读。",
            citation_ids: [],
          },
        ],
        citations: [],
      },
      [],
    )
    expect(parsed).not.toBeNull()
    expect(parsed!.blocks.map((b) => b.kind)).toEqual([
      "markdown",
      "degraded",
      "degraded",
      "markdown",
    ])
  })

  it("formats reasoning effort labels and tokenizes Python code lines", () => {
    expect(formatReasoningEffortLabel("xhigh")).toBe("极高")
    expect(formatReasoningEffortLabel("high")).toBe("高")
    const tokens = tokenizeCodeLine('def calc(x): # note\n', "python")
    expect(tokens.some((t) => t.type === "keyword" && t.text === "def")).toBe(true)
    expect(tokens.some((t) => t.type === "func" && t.text === "calc")).toBe(true)
    expect(tokens.some((t) => t.type === "comment")).toBe(true)
  })
})
