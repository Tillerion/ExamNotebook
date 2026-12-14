import { describe, expect, it } from "vitest"
import {
  distillSpecToMarkdown,
  distillTurnForTarget,
  type ConversationExportTurn,
} from "./conversationExport"

describe("conversationExport distiller (Obsidian OFM vs Standard Markdown)", () => {
  it("distills BoundaryCard, Quiz, Flashcards, DataTable, and MermaidDiagram into clean OFM", () => {
    const spec = {
      root: "root",
      elements: {
        root: {
          type: "Stack",
          props: {},
          children: ["b1", "q1", "f1", "t1", "m1"],
        },
        b1: {
          type: "BoundaryCard",
          props: {
            title: "柯西不等式适用边界",
            premises: ["实数域内成立"],
            failureBoundaries: ["忽略取等条件检验"],
            workarounds: ["写出等号成立点"],
          },
        },
        q1: {
          type: "Quiz",
          props: {
            question: "主码能否取 NULL？",
            options: ["不能", "可以"],
            answer: "A",
            explanation: "实体完整性规定主属性不可为空。",
          },
        },
        f1: {
          type: "Flashcards",
          props: {
            title: "核心闪卡",
            cards: [{ front: "实体完整性", back: "主属性非空" }],
          },
        },
        t1: {
          type: "DataTable",
          props: {
            title: "约束对比",
            columns: ["约束", "作用"],
            rows: [["实体完整性", "主码非空"]],
          },
        },
        m1: {
          type: "MermaidDiagram",
          props: {
            code: "graph LR\n  A[主表] --> B[从表]",
          },
        },
      },
    }

    const ofm = distillSpecToMarkdown(spec, "obsidian")
    expect(ofm).toContain("> [!warning] 柯西不等式适用边界")
    expect(ofm).toContain("> [!tip]- 参考答案与解析")
    expect(ofm).toContain("实体完整性 :: 主属性非空")
    expect(ofm).toContain("| 约束 | 作用 |")
    expect(ofm).toContain("```mermaid")

    const standard = distillSpecToMarkdown(spec, "standard")
    expect(standard).not.toContain("[!warning]")
    expect(standard).toContain("⚠️ **柯西不等式适用边界**")
    expect(standard).toContain("| 正面（提问/概念） | 背面（答案/要点） |")
  })

  it("extracts inline SVG into asset placeholder in export mode and toggles widget html cleanly", async () => {
    const turn: ConversationExportTurn = {
      turnIndex: 1,
      userMessageId: "u1",
      assistantMessageId: "a1",
      userQuestion: "画一个供需图并给个小交互实验",
      attachments: [],
      citations: [],
      summaryTitle: "画一个供需图并给个小交互实验",
      hasVisuals: true,
      hasWidgets: true,
      parsed: {
        kind: "v4",
        parts: [
          {
            id: "md-0",
            kind: "markdown",
            content:
              "供需平衡如下：\n\n```svg\n<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 100 100\"><line x1=\"10\" y1=\"90\" x2=\"90\" y2=\"10\" stroke=\"#2563eb\"/></svg>\n```",
            streaming: false,
          },
          {
            id: "w-1",
            kind: "widget",
            stage: "ready",
            meta: { title: "供需均衡实验", libs: [] },
            style: "body { color: #111; }",
            html: "<div>Slider Demo</div>",
            script: "console.log('ok')",
            raw: "",
            streaming: false,
          },
        ],
        answer: {
          schema_version: 4,
          mode: "mixed",
          provider: "hub",
          raw_text: "供需图与交互实验",
          citations: [],
        },
      },
    }

    // In-app note preserves inline SVG directly
    const forNote = await distillTurnForTarget(turn, { target: "note" })
    expect(forNote.answerMarkdown).toContain("```svg")
    expect(forNote.capturedAssets).toHaveLength(0)

    // Obsidian export with widget HTML enabled extracts both SVG and standalone HTML
    const forObsWithHtml = await distillTurnForTarget(turn, {
      target: "obsidian",
      includeImages: true,
      includeWidgetHtml: true,
    })
    expect(forObsWithHtml.capturedAssets.map((a) => a.kind)).toEqual(["svg", "widget_html"])
    expect(forObsWithHtml.answerMarkdown).toContain("{{EXPORT_ASSET:t1_svg_1}}")
    expect(forObsWithHtml.answerMarkdown).toContain("{{EXPORT_ASSET:t1_widget_1}}")

    // Obsidian export with widget HTML disabled omits HTML asset while keeping summary & SVG
    const forObsNoHtml = await distillTurnForTarget(turn, {
      target: "obsidian",
      includeImages: true,
      includeWidgetHtml: false,
    })
    expect(forObsNoHtml.capturedAssets.map((a) => a.kind)).toEqual(["svg"])
    expect(forObsNoHtml.answerMarkdown).toContain("已省略离线 .html 附件")
  })
})
