import { describe, expect, test } from "vitest"
import {
  buildSimpleMindMapThemeConfig,
  markdownToSimpleMindMapTree,
  stripRichTextForXMind,
} from "./simpleMindMapAdapter"

describe("simpleMindMapAdapter", () => {
  test("parses Markdown headings and nested bullets into colored XMind card tree", () => {
    const md = [
      "# 微观经济学核心框架",
      "## 消费者行为",
      "- **无差异曲线**与 $MRS_{xy} = \\frac{MU_x}{MU_y}$",
      "  - 边际替代率递减",
      "- 预算约束线 $P_x X + P_y Y = I$",
      "## 生产者理论",
      "- 规模报酬递增",
    ].join("\n")

    const tree = markdownToSimpleMindMapTree(md, "fallback", "card", false)
    expect(tree.data.plainText).toBe("微观经济学核心框架")
    expect(tree.data.fontWeight).toBe("bold")
    expect(tree.children).toHaveLength(2)

    const consumer = tree.children[0]
    expect(consumer.data.plainText).toBe("消费者行为")
    expect(consumer.data.fillColor).toBe("#c3dcff")
    expect(consumer.data.borderWidth).toBe(1)
    expect(consumer.data.fontWeight).toBe("bold")
    expect(consumer.children).toHaveLength(2)

    const mrs = consumer.children[0]
    expect(mrs.data.richText).toBe(true)
    expect(mrs.data.text).toContain("<math")
    expect(mrs.data.text).toContain("New Computer Modern Math")
    expect(mrs.data.text).toContain("KaTeX_Main")
    // #8 Tall fraction nodes include generous vertical padding & line-height to avoid foreignObject clipping
    expect(mrs.data.text).toContain("line-height:1.85")
    expect(mrs.data.text).toContain("padding:5px 2px")
    expect(mrs.data.plainText).toContain("无差异曲线")
    expect(mrs.data.fillColor).toBe("#c9eee7")
    expect(mrs.data.borderWidth).toBe(1)
    expect(mrs.children).toHaveLength(1)
    expect(mrs.children[0].data.plainText).toBe("边际替代率递减")
    // Level 3+ leaf nodes MUST also render pastel cards (never transparent)
    expect(mrs.children[0].data.fillColor).not.toBe("transparent")
    expect(mrs.children[0].data.fillColor).toBe("#e9f6ff")
    expect(mrs.children[0].data.borderWidth).toBe(1)

    // Producer branch gets second XMind palette color
    expect(tree.children[1].data.fillColor).toBe("#ffe2e2")

    // XMind export strips MathML HTML back to clean plainText
    const clean = stripRichTextForXMind(tree)
    expect(clean.children[0].children[0].data.text).not.toContain("<math")
    expect(clean.children[0].children[0].data.text).toContain("无差异曲线")
  })

  test("supports line style with nodeUseLineStyle and bold font weights", () => {
    const tree = markdownToSimpleMindMapTree("# 主题\n- 分支 A\n- 分支 B", "主题", "line", false)
    expect(tree.data.borderWidth).toBe(2)
    expect(tree.children[0].data.fillColor).toBe("transparent")
    expect(tree.children[0].data.fontWeight).toBe("bold")

    const lineCfg = buildSimpleMindMapThemeConfig("line", "mindMap", false)
    expect(lineCfg.nodeUseLineStyle).toBe(true)
    const fishboneCfg = buildSimpleMindMapThemeConfig("line", "fishbone", false)
    expect(fishboneCfg.nodeUseLineStyle).toBe(false)
  })

  test("handles empty markdown gracefully", () => {
    const tree = markdownToSimpleMindMapTree("", "微观复习导图", "card", false)
    expect(tree.data.plainText).toBe("微观复习导图")
    expect(tree.children).toEqual([])
  })
})
