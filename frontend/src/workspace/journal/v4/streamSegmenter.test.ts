import { describe, expect, test } from "vitest"
import { parseV4StreamIncremental } from "./streamSegmenter"

describe("parseV4StreamIncremental", () => {
  test("parses alternating markdown, spec, and widget segments with stable IDs", () => {
    const chunk1 = "第一段解释 $Q_d = 100 - 2P$，单价 $100。\n\n"
    const p1 = parseV4StreamIncremental(chunk1, true)
    expect(p1).toHaveLength(1)
    expect(p1[0]).toMatchObject({
      id: "markdown-0",
      kind: "markdown",
      streaming: true,
    })

    const chunk2 =
      chunk1 +
      "```spec\n" +
      '{"op":"add","path":"/root","value":"card1"}\n' +
      '{"op":"add","path":"/elements","value":{}}\n' +
      '{"op":"add","path":"/elements/card1","value":{"type":"Callout","props":{"title":"要点","content":"均衡条件"}}}\n'
    const p2 = parseV4StreamIncremental(chunk2, true)
    expect(p2).toHaveLength(2)
    expect(p2[0]).toMatchObject({ id: "markdown-0", kind: "markdown", streaming: false })
    expect(p2[1]).toMatchObject({
      id: "spec-1",
      kind: "spec",
      streaming: true,
      patchesApplied: 3,
      skippedLineCount: 0,
    })
    if (p2[1]?.kind === "spec") {
      expect(p2[1].spec?.root).toBe("card1")
      expect(p2[1].spec?.elements.card1?.type).toBe("Callout")
    }

    const chunk3 =
      chunk2 +
      "```\n\n中间正文。\n\n```widget\n" +
      '<!-- meta {"title":"矩阵演示","height":320,"libs":["katex","three"]} -->\n' +
      "<style>.box{color:red;}</style>\n" +
      '<div id="app">hi</div>\n' +
      "<script>console.log(1)</script>\n" +
      "```\n\n结尾总结。"
    const p3 = parseV4StreamIncremental(chunk3, false)
    expect(p3.map((part) => `${part.id}:${part.kind}:${part.streaming}`)).toEqual([
      "markdown-0:markdown:false",
      "spec-1:spec:false",
      "markdown-2:markdown:false",
      "widget-3:widget:false",
      "markdown-4:markdown:false",
    ])
    const widget = p3[3]
    expect(widget?.kind).toBe("widget")
    if (widget?.kind === "widget") {
      expect(widget.meta).toEqual({
        title: "矩阵演示",
        height: 320,
        libs: ["katex", "three"],
      })
      expect(widget.style).toContain(".box{color:red;}")
      expect(widget.html).toContain('<div id="app">hi</div>')
      expect(widget.script).toContain("console.log(1)")
      expect(widget.stage).toBe("ready")
    }
  })

  test("holds back tentative opening fence prefixes while streaming to prevent flicker", () => {
    const base = "解释内容。\n"
    expect(parseV4StreamIncremental(base + "```", true)).toHaveLength(1)
    const held = parseV4StreamIncremental(base + "```sp", true)
    expect(held).toHaveLength(1)
    expect(held[0]?.kind === "markdown" ? held[0].content : "").toBe("解释内容。")

    // Normal language fence like ```python is emitted immediately
    const py = parseV4StreamIncremental(base + "```py", true)
    expect(py).toHaveLength(1)
    expect(py[0]?.kind === "markdown" ? py[0].content : "").toContain("```py")
  })

  test("does not split spec/widget fences nested inside outer markdown code blocks", () => {
    const md = [
      "示例用法：",
      "",
      "````markdown",
      "```spec",
      '{"op":"add","path":"/root","value":"x"}',
      "```",
      "````",
      "",
      "正文继续。",
    ].join("\n")
    const parts = parseV4StreamIncremental(md, false)
    expect(parts).toHaveLength(1)
    expect(parts[0]?.kind).toBe("markdown")
  })

  test("skips malformed JSONL lines and incomplete trailing JSONL patch during streaming", () => {
    const streamingRaw = [
      "```spec",
      '{"op":"add","path":"/root","value":"r1"}',
      "not json at all",
      '{"op":"add","path":"/__proto__/polluted","value":1}',
      '{"op":"add","path":"/elements","value":{"r1":{"type":"Separator","props":{}}}}',
      '{"op":"add","path":"/partial',
    ].join("\n")

    const partial = parseV4StreamIncremental(streamingRaw, true)
    expect(partial).toHaveLength(1)
    const specPart = partial[0]
    expect(specPart?.kind).toBe("spec")
    if (specPart?.kind === "spec") {
      expect(specPart.patchesApplied).toBe(2)
      // Incomplete trailing line is buffered until newline or stream end
      expect(specPart.skippedLineCount).toBe(2)
      expect(specPart.spec?.root).toBe("r1")
      expect(({} as Record<string, unknown>).polluted).toBeUndefined()
    }

    const finished = parseV4StreamIncremental(streamingRaw, false)
    if (finished[0]?.kind === "spec") {
      expect(finished[0].skippedLineCount).toBe(3)
      expect(finished[0].streaming).toBe(false)
    }
  })

  test("tracks widget streaming stages: buffering -> preview -> ready", () => {
    const buffering = parseV4StreamIncremental(
      '```widget\n<!-- meta {"title":"T","libs":["echarts","invalid"]} -->\n<style>.a{color:',
      true,
    )
    expect(buffering[0]?.kind).toBe("widget")
    if (buffering[0]?.kind === "widget") {
      expect(buffering[0].stage).toBe("buffering")
      expect(buffering[0].meta.libs).toEqual(["echarts"])
    }

    const preview = parseV4StreamIncremental(
      '```widget\n<!-- meta {"title":"T","height":9999} -->\n<style>.a{color:#111;}</style>\n<div id="chart"></div>\n<script>const x =',
      true,
    )
    if (preview[0]?.kind === "widget") {
      expect(preview[0].stage).toBe("preview")
      expect(preview[0].meta.height).toBe(3200)
      expect(preview[0].html).toContain('id="chart"')
      expect(preview[0].script).toBe("")
    }
  })

  test("shares single message-level spec pattern without resetting earlier spec IDs", () => {
    const full = [
      "引言",
      "```spec",
      '{"op":"add","path":"/root","value":"s1"}',
      '{"op":"add","path":"/elements","value":{"s1":{"type":"Slider","props":{"label":"a","min":0,"max":10,"step":1,"value":{"$bindState":"/a"}}}}}',
      "```",
      "中间解析",
      "```spec",
      '{"op":"add","path":"/root","value":"c1"}',
      '{"op":"add","path":"/elements","value":{"c1":{"type":"MetricRow","props":{"items":[{"label":"结果","value":{"$state":"/a"}}]}}}}',
      "```",
    ].join("\n")
    const parts = parseV4StreamIncremental(full, false)
    expect(parts.map((p) => p.id)).toEqual([
      "markdown-0",
      "spec-1",
      "markdown-2",
      "spec-3",
    ])
  })

  test("parses native mermaid, chart/echarts/vis-chart fences, and shorthand single-component spec cleanly", () => {
    const raw = [
      "下面给你一张 ER 图：",
      "```mermaid",
      "erDiagram",
      '  STUDENT }o--o{ COURSE : "选修"',
      "```",
      "",
      "分值分布如下：",
      "```chart",
      '{"title":"各题型分值","chartType":"bar","categories":["单选","填空"],"series":[{"name":"分值","data":[10,15]}]}',
      "```",
      "",
      "```vis-chart",
      "title: 章节权重",
      "type: pie",
      "- 第6章: 20",
      "- 第7章: 25",
      "```",
      "",
      "```spec",
      '{"type":"BoundaryCard","props":{"title":"不考范围","failureBoundaries":["第8-10章不考"]}}',
      "```",
    ].join("\n")

    const parts = parseV4StreamIncremental(raw, false)
    const specParts = parts.filter((p) => p.kind === "spec")
    expect(specParts).toHaveLength(4)

    expect(specParts[0]?.spec?.elements.mermaid?.type).toBe("MermaidDiagram")
    expect(String(specParts[0]?.spec?.elements.mermaid?.props.chart)).toContain("erDiagram")

    expect(specParts[1]?.spec?.elements.chart?.type).toBe("Chart")
    expect(specParts[1]?.spec?.elements.chart?.props.title).toBe("各题型分值")

    expect(specParts[2]?.spec?.elements.chart?.type).toBe("Chart")
    expect(specParts[2]?.spec?.elements.chart?.props.categories).toEqual(["第6章", "第7章"])

    expect(specParts[3]?.spec?.elements.root?.type).toBe("BoundaryCard")
    expect(specParts[3]?.spec?.elements.root?.props.title).toBe("不考范围")
  })

  test("recovers trailing unclosed <script> when ```widget fence closes, while keeping preview safe during streaming", () => {
    const partialStream = [
      "```widget",
      '<!-- meta {"title":"利润曲线","height":380,"libs":["echarts"]} -->',
      "<style>.wrap .box { display: grid; }</style>",
      '<div class="wrap"><div id="plot"></div></div>',
      "<script>",
      "(function(){ const chart = window.echarts.init(document.getElementById('plot'));",
    ].join("\n")

    const whileStreaming = parseV4StreamIncremental(partialStream, true)
    expect(whileStreaming).toHaveLength(1)
    if (whileStreaming[0]?.kind === "widget") {
      expect(whileStreaming[0].stage).toBe("preview")
      expect(whileStreaming[0].script).toBe("")
      expect(whileStreaming[0].html).not.toContain("<script")
    }

    const closedWithoutEndScript = `${partialStream}\n})();\n\`\`\``
    const afterClose = parseV4StreamIncremental(closedWithoutEndScript, false)
    expect(afterClose).toHaveLength(1)
    if (afterClose[0]?.kind === "widget") {
      expect(afterClose[0].stage).toBe("ready")
      expect(afterClose[0].style).toContain(".wrap .box")
      expect(afterClose[0].script).toContain("window.echarts.init")
      expect(afterClose[0].html).not.toContain("<script")
    }

    // ```html fence carrying <!-- meta {...} --> auto-upgrades to interactive widget
    const htmlFenceWidget = [
      "拖滑块直接看：",
      "```html",
      '<!-- meta {"title":"矩阵变换实验室","height":500,"libs":[]} -->',
      "<style>.lt-wrap{display:flex}</style>",
      '<div class="lt-wrap"><canvas id="c"></canvas></div>',
      "<script>console.log('ok')</script>",
      "```",
    ].join("\n")
    const upgraded = parseV4StreamIncremental(htmlFenceWidget, false)
    expect(upgraded.map((p) => p.kind)).toEqual(["markdown", "widget"])
    if (upgraded[1]?.kind === "widget") {
      expect(upgraded[1].meta.title).toBe("矩阵变换实验室")
      expect(upgraded[1].script).toContain("console.log('ok')")
    }

    // Spec JSON with swapped trailing brackets ("}}]}") auto-repairs cleanly
    const swappedSpec = [
      "检验一下：",
      "```spec",
      '{"type":"Quiz","props":{"title":"m:n测试","questions":[{"id":"q1","questionType":"single","prompt":"选哪项？","options":[{"id":"A","text":"独立成表"}],"correctOptionId":"A","explanation":"必须独立成表。"}}]}',
      "```",
    ].join("\n")
    const repaired = parseV4StreamIncremental(swappedSpec, false)
    expect(repaired.map((p) => p.kind)).toEqual(["markdown", "spec"])
    if (repaired[1]?.kind === "spec") {
      expect(repaired[1].spec?.elements.root?.type).toBe("Quiz")
    }
  })
})
