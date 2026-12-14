// @vitest-environment jsdom
import { act } from "react"
import { createRoot, type Root } from "react-dom/client"
import { afterEach, describe, expect, test, vi } from "vitest"
import { SafeMarkdownContent } from "../SafeMarkdownContent"
import { AnswerCitations } from "../AnswerCitations"
import type { CitationSnapshot } from "../types"
import { v4ComputedFunctions } from "./catalog"
import { RetrievalTracePill } from "./RetrievalTracePill"
import { extractMermaidSvgDims, healMermaidSyntax, sanitizeMermaidSvg } from "./MermaidDiagramView"
import { V4ComponentBoundary } from "./registry"
import { parseV4StreamIncremental } from "./streamSegmenter"
import { V4MessageView } from "./V4MessageView"
import {
  buildInteractiveSandboxHtml,
  loadOfflineSandboxLibs,
  processPartialHtml,
  readSandboxThemeSnapshot,
  SANDBOX_CSP,
  SANDBOX_PERMISSIONS,
  WidgetSandboxFrame,
} from "./WidgetSandboxFrame"

;(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const roots: Root[] = []

function mountJsx(node: React.ReactNode): HTMLElement {
  const container = document.createElement("div")
  document.body.appendChild(container)
  const root = createRoot(container)
  roots.push(root)
  act(() => {
    root.render(node)
  })
  return container
}

afterEach(() => {
  while (roots.length > 0) {
    const r = roots.pop()
    act(() => {
      r?.unmount()
    })
  }
  document.body.innerHTML = ""
})

describe("v4Renderer Phase A Task 2", () => {
  test("preserves $100 currency disambiguation, nested math, and renders clickable [C1] inline chips", () => {
    const citations = new Map<string, CitationSnapshot>([
      [
        "C1",
        {
          citation_id: "C1",
          source_id: "src-1",
          source_version: 1,
          index_version: 1,
          filename: "微观经济学.pdf",
          locator: { kind: "pdf", page: 12 },
          excerpt: "均衡价格 $P^*$。",
          origin: "course",
        },
      ],
    ])
    const onOpenCitation = vi.fn()
    const el = mountJsx(
      <SafeMarkdownContent
        content={"价格为 $100 时，均衡方程 $Q_d = Q_s$ 成立 [C1]。\n\n- 第一层\n    - 嵌套 $$\\frac{a}{b}$$"}
        citations={citations}
        onOpenCitation={onOpenCitation}
      />,
    )
    expect(el.textContent).toContain("$100")
    expect(el.querySelectorAll('[data-math-mode="inline"]').length).toBeGreaterThanOrEqual(1)
    expect(el.querySelectorAll('[data-math-mode="display"]').length).toBe(1)

    const chip = el.querySelector(".sn-v4-citation-chip") as HTMLButtonElement | null
    expect(chip).not.toBeNull()
    expect(chip?.textContent).toBe("[C1]")
    act(() => {
      chip?.click()
    })
    expect(onOpenCitation).toHaveBeenCalledWith(citations.get("C1"))
  })

  test("shares message-level StateStore across two spec segments and evaluates $computed evalMath/formatNumber", () => {
    const raw = [
      "上方调节参数：",
      "```spec",
      '{"op":"add","path":"/root","value":"ctrl"}',
      '{"op":"add","path":"/state","value":{"demandA":120,"supplyC":20}}',
      '{"op":"add","path":"/elements","value":{"ctrl":{"type":"Slider","props":{"label":"需求截距 a","min":60,"max":180,"step":10,"value":{"$bindState":"/demandA"},"unit":"元"}}}}',
      "```",
      "",
      "中间解析文字。",
      "",
      "```spec",
      '{"op":"add","path":"/root","value":"panel"}',
      '{"op":"add","path":"/elements","value":{"panel":{"type":"Stack","props":{"direction":"vertical","gap":"md"},"children":["metrics","plot"]},"metrics":{"type":"MetricRow","props":{"items":[{"label":"均衡价格 P*","value":{"$computed":"formatNumber","args":{"value":{"$computed":"evalMath","args":{"expr":"(a - c) / 4","a":{"$state":"/demandA"},"c":{"$state":"/supplyC"}}},"precision":2,"unit":" 元"}}}]}},"plot":{"type":"CoordinatePlot","props":{"title":"供需曲线","xMin":0,"xMax":80,"yMin":0,"yMax":160,"params":{"a":{"$state":"/demandA"},"c":{"$state":"/supplyC"}},"curves":[{"name":"需求 D","expr":"a - 2 * x","tone":"primary"},{"name":"供给 S","expr":"c + 2 * x","style":"dashed","tone":"secondary"}]}}}}',
      "```",
    ].join("\n")

    const onUiStateChange = vi.fn()
    const el = mountJsx(<V4MessageView rawText={raw} onUiStateChange={onUiStateChange} />)

    // Initial (120 - 20)/4 = 25 元
    expect(el.textContent).toContain("25 元")
    expect(el.querySelectorAll('[data-v4-component="CoordinatePlot"] path').length).toBeGreaterThanOrEqual(2)

    // Slide demandA to 140 -> (140 - 20)/4 = 30 元
    const rangeInput = el.querySelector('input[type="range"]') as HTMLInputElement
    expect(rangeInput).not.toBeNull()
    act(() => {
      const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set
      nativeSetter?.call(rangeInput, "140")
      rangeInput.dispatchEvent(new Event("input", { bubbles: true }))
      rangeInput.dispatchEvent(new Event("change", { bubbles: true }))
    })
    expect(el.textContent).toContain("30 元")
    expect(onUiStateChange).toHaveBeenCalled()
    expect(onUiStateChange.mock.calls.at(-1)?.[0]?.demandA).toBe(140)
  })

  test("renders StepScaffold progressive steps, BoundaryCard, ClarifyCard, and restores ui_state", () => {
    const raw = [
      "```spec",
      '{"op":"add","path":"/root","value":"rootStack"}',
      '{"op":"add","path":"/elements","value":{"rootStack":{"type":"Stack","props":{"gap":"md"},"children":["scaf","bound","clarify"]},"scaf":{"type":"StepScaffold","props":{"title":"分步求极值","statePath":"/scaf1","steps":[{"title":"确定定义域","hint":"先看分母与偶次根号","content":"$x > 0$"},{"title":"求导找驻点","content":"$f\'(x)=0$"},{"title":"验证二阶导","content":"$f\'\'(x)>0$ 为极小值"}]}},"bound":{"type":"BoundaryCard","props":{"title":"洛必达法则适用边界","concept":"极限未定式","taxonomy":[{"category":"0/0 或 ∞/∞","highlight":true,"whenToUse":"直接求导比"},{"category":"其他未定式 (0·∞, 1^∞)","whenToUse":"先化为分式"}],"premises":["分子分母在去心邻域可导"],"failureBoundaries":["导数极限振荡不存在时失效"],"workarounds":["改用泰勒展开"]}},"clarify":{"type":"ClarifyCard","props":{"question":"你想先看哪一部分？","options":[{"id":"opt1","label":"只看第一步动机","prompt":"解释第一步为什么要这样变形"}]}}}}',
      "```",
    ].join("\n")

    const onUiStateChange = vi.fn()
    const onSelectClarify = vi.fn()
    const el = mountJsx(
      <V4MessageView
        rawText={raw}
        initialUiState={{ scaf1: 1 }}
        onUiStateChange={onUiStateChange}
        onSelectClarify={onSelectClarify}
      />,
    )

    expect(el.textContent).toContain("已展开 1 / 3 步")
    expect(el.textContent).toContain("确定定义域")
    expect(el.textContent).not.toContain("验证二阶导")
    expect(el.textContent).toContain("洛必达法则适用边界")
    expect(el.textContent).toContain("改用泰勒展开")

    const nextStepBtn = Array.from(el.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("展开下一步"),
    )
    act(() => {
      nextStepBtn?.click()
    })
    expect(el.textContent).toContain("已展开 2 / 3 步")
    expect(el.textContent).toContain("求导找驻点")
    expect(onUiStateChange.mock.calls.at(-1)?.[0]?.scaf1).toBe(2)

    const clarifyBtn = el.querySelector(".sn-v4-clarify-opt") as HTMLButtonElement | null
    act(() => {
      clarifyBtn?.click()
    })
    expect(onSelectClarify).toHaveBeenCalledWith(
      expect.objectContaining({ optionId: "opt1", label: "只看第一步动机" }),
    )
  })

  test("degrades unknown/failing components locally via ElementErrorBoundary without breaking siblings", () => {
    const spyErr = vi.spyOn(console, "error").mockImplementation(() => {})
    const spyWarn = vi.spyOn(console, "warn").mockImplementation(() => {})
    try {
      const Bomb = () => {
        throw new Error("boom inside child")
      }
      const boundaryEl = mountJsx(
        <div>
          <V4ComponentBoundary componentType="TestWidget">
            <Bomb />
          </V4ComponentBoundary>
          <div>相邻内容正常</div>
        </div>,
      )
      expect(boundaryEl.textContent).toContain("组件 TestWidget 已局部降级")
      expect(boundaryEl.textContent).toContain("boom inside child")
      expect(boundaryEl.textContent).toContain("相邻内容正常")

      const raw = [
        "前面正文完整保留。",
        "",
        "```spec",
        '{"op":"add","path":"/root","value":"box"}',
        '{"op":"add","path":"/elements","value":{"box":{"type":"Stack","props":{},"children":["bad","good"]},"bad":{"type":"NonExistentWidget","props":{}},"good":{"type":"Callout","props":{"title":"幸存组件","content":"其余组件正常工作"}}}}',
        "```",
      ].join("\n")
      const el = mountJsx(<V4MessageView rawText={raw} />)
      expect(el.textContent).toContain("前面正文完整保留")
      expect(el.textContent).toContain("暂不支持的生成式组件：NonExistentWidget")
      expect(el.textContent).toContain("幸存组件")
    } finally {
      spyErr.mockRestore()
      spyWarn.mockRestore()
    }
  })

  test("MermaidDiagram renders fallback card safely on syntax error and sanitizes SVG scripts", async () => {
    const cleaned = sanitizeMermaidSvg(
      '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script><g onclick="evil()"><foreignObject><div>Entity</div></foreignObject></g></svg>',
    )
    expect(cleaned).not.toContain("<script")
    expect(cleaned).not.toContain("onclick")
    expect(cleaned).toContain("Entity")

    const el = mountJsx(
      <V4MessageView
        rawText={[
          "```spec",
          '{"op":"add","path":"/root","value":"m1"}',
          '{"op":"add","path":"/elements","value":{"m1":{"type":"MermaidDiagram","props":{"title":"ER图","chart":"not a valid mermaid %%% syntax"}}}}',
          "```",
        ].join("\n")}
      />,
    )
    await act(async () => {
      await new Promise((r) => setTimeout(r, 80))
    })
    expect(el.querySelector('[data-v4-component="MermaidDiagram"]')).not.toBeNull()
    expect(el.querySelector('[data-mermaid-fallback="true"]')).not.toBeNull()
    expect(el.textContent).toContain("ER图")
  })

  test("Level 3 WidgetSandboxFrame enforces strict sandbox, zero-CDN CSP, and local offline KaTeX/ECharts/Three injection", async () => {
    expect(SANDBOX_PERMISSIONS).toBe("allow-scripts")
    expect(SANDBOX_PERMISSIONS).not.toContain("allow-same-origin")
    expect(SANDBOX_CSP).toContain("connect-src 'none'")
    expect(SANDBOX_CSP).toContain("default-src 'none'")

    expect(processPartialHtml("<div><span>半截<di")).toBe("<div><span>半截</span></div>")

    const libs = await loadOfflineSandboxLibs(["katex", "echarts", "three"])
    expect(libs.katexCss).toContain("data:font/woff2;base64,")
    expect(libs.katexCss).not.toMatch(/https?:\/\//i)
    expect(libs.katexJs).toContain("katex")
    expect(libs.echartsJs).toContain("echarts")
    expect(libs.threeJs).toContain("THREE")

    const doc = buildInteractiveSandboxHtml({
      widgetId: "w-1",
      style: ".box{color:var(--sn-accent);}",
      html: '<div id="app">3D</div>',
      script: 'const evilClose = "</script>"; console.log(typeof THREE);',
      initialState: { angle: 30 },
      theme: readSandboxThemeSnapshot(),
      libs,
    })
    expect(doc).toContain(`content="${SANDBOX_CSP}"`)
    expect(doc).toContain('const evilClose = "<\\/script>"')
    expect(doc).toContain("window.StudySandbox")
    expect(doc).not.toMatch(/<script[^>]+src=["']https?:\/\//i)
    expect(doc).not.toMatch(/<link[^>]+href=["']https?:\/\//i)

    const parts = parseV4StreamIncremental(
      '```widget\n<!-- meta {"title":"3D曲面","height":360,"libs":["katex","echarts","three"]} -->\n<style>.x{}</style>\n<div id="scene"></div>\n<script>console.log(1)</script>\n```',
      false,
    )
    const widgetPart = parts[0]
    expect(widgetPart?.kind).toBe("widget")
    if (widgetPart?.kind === "widget") {
      const el = mountJsx(<WidgetSandboxFrame part={widgetPart} />)
      // Wait for async virtual module import
      await act(async () => {
        await new Promise((r) => setTimeout(r, 80))
      })
      const iframe = el.querySelector("iframe")
      expect(iframe).not.toBeNull()
      expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts")
      expect(iframe?.getAttribute("srcdoc")).toContain("connect-src 'none'")
    }
  })

  test("gradeQuiz computed function grades single, multiple, true_false, and numeric tolerance questions", () => {
    const res = v4ComputedFunctions.gradeQuiz({
      questions: [
        { id: "q1", questionType: "single", prompt: "1+1=?", correctOptionId: "B", explanation: "2" },
        { id: "q2", questionType: "multiple", prompt: "选AB", correctOptionIds: ["A", "B"], explanation: "AB" },
        { id: "q3", questionType: "numeric", prompt: "pi", numericAnswer: 3.14, numericTolerance: 0.02, numericUnit: "rad", explanation: "pi" },
      ],
      answers: { q1: "B", q2: ["B", "A"], q3: "3.15 rad" },
    })
    expect(res).toEqual({ correctCount: 3, total: 3, scorePct: 100, wrongIds: [] })
  })

  test("RetrievalTracePill & AnswerCitations display 2-hop trace and trigger pin_source_ids retry", () => {
    const onPinRetry = vi.fn()
    const trace = {
      strategy: "v2_two_hop",
      selected_source_count: 3,
      pinned_source_ids: ["src-outline"],
      second_hop_triggered: true,
      second_hop_queries: ["BCNF 3NF", "ARIES"],
      read_sources: [
        { source_id: "src-outline", filename: "考纲.md", sections: ["第1-30行"], hit_count: 1 },
        { source_id: "src-book", filename: "数据库系统概论.pdf", sections: ["7.2 BCNF范式"], hit_count: 3 },
      ],
      unread_sources: [
        { source_id: "src-ppt9", filename: "Ch09_故障恢复.pptx", reason: "未命中高相关片段（可点击置顶重答）" },
      ],
      notes: ["已执行自动二跳检索（2 组扩展查询）并融合多源证据。"],
    }

    const el = mountJsx(
      <div>
        <RetrievalTracePill trace={trace} canRetry onPinRetry={onPinRetry} />
        <AnswerCitations
          messageId="msg-trace-1"
          citations={new Map()}
          unreadSources={trace.unread_sources}
          canPinRetry
          onPinRetry={onPinRetry}
        />
      </div>,
    )

    expect(el.textContent).toContain("多路融合 + 二跳")
    expect(el.textContent).toContain("已读取 2 / 3 份资料")
    expect(el.textContent).toContain("保底直读 1 份")
    expect(el.textContent).toContain("已自动二跳")
    expect(el.textContent).toContain("BCNF 3NF")
    expect(el.textContent).toContain("Ch09_故障恢复.pptx")

    const pinBtn = el.querySelector('[data-testid="pin-retry-btn-src-ppt9"]') as HTMLButtonElement | null
    expect(pinBtn).not.toBeNull()
    act(() => {
      pinBtn?.click()
    })
    expect(onPinRetry).toHaveBeenCalledWith("src-ppt9", "Ch09_故障恢复.pptx")

    const citPinBtn = el.querySelector('[data-testid="citation-pin-retry-btn-src-ppt9"]') as HTMLButtonElement | null
    expect(citPinBtn).not.toBeNull()
    act(() => {
      citPinBtn?.click()
    })
    expect(onPinRetry).toHaveBeenCalledTimes(2)
  })

  test("separates actual references at the end of math without changing intervals or code", () => {
    const citations = new Map<string, CitationSnapshot>(["S1", "S2"].map(id => [id, {
      citation_id: id, origin: "course", source_id: id, filename: id + ".md",
      source_version: 1, index_version: 1, locator: { kind: "text", line_start: 1, line_end: 1 },
      excerpt: "水位",
    }]))
    const rawText = "$$19.65 - 13.25 = 6.40 \\text{ 米} [S1, S2]$$\n\n结果 $6.40 [S1]$。区间 $x \\in [S1, S2]$。\n\n" + "`[S1, S2]`"
    const hidden = mountJsx(<V4MessageView rawText={rawText} citations={citations} citationDisplay="hidden" />)
    const math = hidden.querySelectorAll("[data-math-rendered]")
    expect(math.length).toBe(3)
    expect(math[0].textContent).not.toContain("S1")
    expect(math[1].textContent).not.toContain("S1")
    expect(math[2].textContent).toContain("S1")
    expect(hidden.querySelector("code")?.textContent).toBe("[S1, S2]")
    const onOpenCitation = vi.fn()
    const visible = mountJsx(<V4MessageView rawText={rawText} citations={citations}
      citationDisplay="inline" onOpenCitation={onOpenCitation} />)
    const chips = visible.querySelectorAll<HTMLButtonElement>(".sn-v4-citation-chip")
    expect(chips).toHaveLength(3)
    act(() => { chips[1].click() })
    expect(onOpenCitation).toHaveBeenCalledWith(citations.get("S2"))
  })

  test("keeps Chinese sentences readable when the hidden citation is the subject", () => {
    const el = mountJsx(<V4MessageView
      rawText={"负责人姓名：资料未记载。[S2] 中该记录只给出批次 [S2]。\n\n【S3】中提到编号。\n\n原文 [S4] 中的表格。\n\n[S5] 中国地理。\n\n`[S2] 中该记录`"}
      citationDisplay="hidden"
    />)
    expect(el.textContent).toContain("资料未记载。资料中该记录只给出批次。")
    expect(el.textContent).toContain("资料中提到编号。")
    expect(el.textContent).not.toContain("原文资料")
    expect(el.textContent).not.toContain("资料中国")
    expect(el.querySelector("code")?.textContent).toBe("[S2] 中该记录")
  })

  test("preserves DOM node identity across streaming tokens (zero-flicker) and toggles hidden vs inline [S1] citations", () => {
    const container = document.createElement("div")
    document.body.appendChild(container)
    const root = createRoot(container)
    roots.push(root)

    act(() => {
      root.render(
        <SafeMarkdownContent
          content={"第一段稳定结论 [S1]。\n\n第二段正在"}
          streaming
          citationDisplay="hidden"
        />,
      )
    })

    const firstParagraphBefore = container.querySelector("p")
    expect(firstParagraphBefore).not.toBeNull()
    expect(container.textContent).not.toContain("[S1]")
    expect(container.textContent).toContain("第一段稳定结论。")

    for (const suffix of ["流", "式", "输", "出", "内", "容", "。"]) {
      act(() => {
        root.render(
          <SafeMarkdownContent
            content={`第一段稳定结论 [S1]。\n\n第二段正在${suffix}`}
            streaming
            citationDisplay="hidden"
          />,
        )
      })
    }
    const firstParagraphAfter = container.querySelector("p")
    expect(firstParagraphAfter).toBe(firstParagraphBefore)

    const citations = new Map<string, CitationSnapshot>([
      [
        "S1",
        {
          citation_id: "S1",
          origin: "course",
          source_id: "src-1",
          filename: "考纲.md",
          source_version: 1,
          index_version: 1,
          locator: { kind: "text", line_start: 1, line_end: 5 },
          excerpt: "单选 10 分。",
        },
      ],
    ])
    const onOpenCitation = vi.fn()
    act(() => {
      root.render(
        <V4MessageView
          rawText="期末包含单选与填空 [S1][S2]，其余见资料 [S1]。"
          citations={citations}
          citationDisplay="hidden"
          onOpenCitation={onOpenCitation}
        />,
      )
    })
    expect(container.textContent).not.toContain("[S1]")
    expect(container.textContent).not.toContain("[S2]")

    act(() => {
      root.render(
        <V4MessageView
          rawText="期末包含单选与填空 [S1]，其余见资料。"
          citations={citations}
          citationDisplay="inline"
          onOpenCitation={onOpenCitation}
        />,
      )
    })
    const chip = container.querySelector(".sn-v4-citation-chip") as HTMLButtonElement | null
    expect(chip).not.toBeNull()
    act(() => {
      chip?.click()
    })
    expect(onOpenCitation).toHaveBeenCalledTimes(1)
  })

  test("heals common LLM Mermaid ER syntax pitfalls and normalizes Chart series[].data prop", () => {
    const brokenEr = [
      "erDiagram",
      "  STUDENT {",
      "    varchar(20) sno PK",
      "  }",
      "  STUDENT }o--o{ COURSE : 选修(m:n)",
    ].join("\n")
    const healed = healMermaidSyntax(brokenEr)
    expect(healed).toContain("varchar sno PK")
    expect(healed).toContain(': "选修(m:n)"')

    const el = mountJsx(
      <V4MessageView
        rawText={[
          "```chart",
          '{"title":"各题型分值分布","chartType":"bar","categories":["单选","填空","设计"],"series":[{"name":"分值","data":[10,15,20]}]}',
          "```",
        ].join("\n")}
      />,
    )
    expect(el.querySelector('[data-v4-component="Chart"]')).not.toBeNull()
    expect(el.textContent).toContain("各题型分值分布")
    expect(el.textContent).not.toContain("暂无可绘制的图表数据")
  })

  test("AnswerCitations unified bottom pill combines trace + inline citation toggle + pin retry", () => {
    const onToggleInline = vi.fn()
    const onPinRetry = vi.fn()
    const citations = new Map<string, CitationSnapshot>([
      [
        "S1",
        {
          citation_id: "S1",
          origin: "course",
          source_id: "src-outline",
          filename: "考纲.md",
          source_version: 1,
          index_version: 1,
          locator: { kind: "text", line_start: 1, line_end: 10 },
          excerpt: "第7章 ER 图。",
        },
      ],
    ])
    const trace = {
      strategy: "v2_two_hop",
      selected_source_count: 11,
      pinned_source_ids: ["src-outline"],
      second_hop_triggered: true,
      second_hop_queries: ["ER图"],
      read_sources: [{ source_id: "src-outline", filename: "考纲.md", hit_count: 1 }],
      unread_sources: [{ source_id: "src-11", filename: "Ch10.pdf", reason: "未展开" }],
    }
    const el = mountJsx(
      <AnswerCitations
        messageId="msg-unified-1"
        citations={citations}
        retrievalTrace={trace}
        showInlineCitations={false}
        onToggleInlineCitations={onToggleInline}
        canPinRetry
        onPinRetry={onPinRetry}
      />,
    )
    expect(el.textContent).toContain("来源 · 1 份")
    expect(el.textContent).toContain("已读 1/11")
    const toggleBtn = el.querySelector(
      '[data-testid="toggle-inline-citations-msg-unified-1"]',
    ) as HTMLButtonElement | null
    expect(toggleBtn).not.toBeNull()
    act(() => {
      toggleBtn?.click()
    })
    expect(onToggleInline).toHaveBeenCalledTimes(1)
  })

  test("V2-4.6 regressions: Mermaid <br> foreignObject, Quiz alias schema grading, multi-color CoordinatePlot, hidden [S#] in StepScaffold/BoundaryCard, and minimalist WidgetSandboxFrame", async () => {
    // 1. Mermaid v11 <foreignObject> with unclosed <br> must sanitize cleanly without throwing
    const mmdSvg =
      '<svg xmlns="http://www.w3.org/2000/svg"><g><foreignObject width="120" height="40"><div xmlns="http://www.w3.org/1999/xhtml">改用泰勒展开<br>展到与分母同阶</div></foreignObject><script>alert(1)</script><rect onclick="evil()"/></g></svg>'
    const cleanMmd = sanitizeMermaidSvg(mmdSvg)
    expect(cleanMmd).toContain("改用泰勒展开")
    expect(cleanMmd).toContain("展到与分母同阶")
    expect(cleanMmd).not.toContain("<script")
    expect(cleanMmd).not.toContain("onclick")

    // 2. Quiz with LLM alias schema (question / options[].label / answer) must render and grade cleanly
    const quizRaw = [
      "```spec",
      JSON.stringify({
        type: "Quiz",
        props: {
          title: "范式自测",
          questions: [
            {
              question: "某关系模式不存在非主属性对码的部分函数依赖，但存在传递依赖，则最高属于？",
              options: [
                { id: "A", label: "1NF" },
                { id: "B", label: "2NF" },
                { id: "C", label: "3NF" },
              ],
              answer: "B",
              explanation: "消除了部分依赖但仍有传递依赖，属于 2NF [S9]。",
            },
          ],
        },
      }),
      "```",
    ].join("\n")
    const quizEl = mountJsx(<V4MessageView rawText={quizRaw} citationDisplay="hidden" />)
    expect(quizEl.textContent).toContain("某关系模式不存在非主属性")
    expect(quizEl.textContent).toContain("2NF")
    expect(quizEl.querySelector('[data-v4-degraded="Quiz"]')).toBeNull()

    const optBtns = quizEl.querySelectorAll(".sn-quizset-opt") as NodeListOf<HTMLButtonElement>
    expect(optBtns).toHaveLength(3)
    act(() => {
      optBtns[1]?.click()
    })
    const submitBtn = Array.from(quizEl.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("提交判分"),
    )
    act(() => {
      submitBtn?.click()
    })
    expect(quizEl.textContent).toContain("回答正确")
    expect(quizEl.textContent).toContain("得分 1/1（100%）")
    expect(quizEl.textContent).not.toContain("[S9]")

    // 3. CoordinatePlot assigns distinct stroke colors across multi-curve plots when tone is omitted
    const plotRaw = [
      "```spec",
      JSON.stringify({
        type: "CoordinatePlot",
        props: {
          title: "泰勒逼近对比",
          xMin: -1,
          xMax: 1,
          yMin: -1,
          yMax: 2,
          curves: [
            { name: "e^x - 1", expr: "exp(x) - 1" },
            { name: "x", expr: "x" },
            { name: "x + x^2/2", expr: "x + x*x/2" },
          ],
        },
      }),
      "```",
    ].join("\n")
    const plotEl = mountJsx(<V4MessageView rawText={plotRaw} />)
    const curvePaths = Array.from(
      plotEl.querySelectorAll('[data-v4-component="CoordinatePlot"] path[fill="none"]'),
    )
    const strokes = new Set(curvePaths.map((p) => p.getAttribute("stroke")))
    expect(strokes.size).toBe(3)

    // 4. Hidden citation mode strips [S9] inside StepScaffold and BoundaryCard, and step.formula handles $...$ & mixed CJK+math
    const pedRaw = [
      "```spec",
      JSON.stringify({
        type: "StepScaffold",
        props: {
          title: "SQL 拆解",
          problemContext: "结合教材 [S9] 练习。",
          steps: [
            {
              title: "写 SELECT",
              prompt: "$Sno$ 只出现在左部说明什么？",
              content: "先确定目标列 [S9]。",
              formula: "$X^{+}=\\{A \\mid X \\to A\\}$",
            },
            {
              title: "看主属性",
              content: "判定范式。",
              formula: "\\text{非主属性集}=\\varnothing \\Rightarrow R\\in 2NF",
            },
          ],
        },
      }),
      "```",
      "",
      "```spec",
      JSON.stringify({
        type: "BoundaryCard",
        props: {
          title: "适用边界",
          premises: ["仅限单表或已连接表 [S9]。"],
        },
      }),
      "```",
    ].join("\n")
    const pedEl = mountJsx(<V4MessageView rawText={pedRaw} citationDisplay="hidden" />)
    expect(pedEl.textContent).toContain("先确定目标列。")
    expect(pedEl.textContent).not.toContain("[S9]")
    expect(pedEl.querySelectorAll(".sn-v4-scaffold-formula .katex").length).toBeGreaterThanOrEqual(1)
    expect(pedEl.querySelector(".sn-v4-scaffold-formula")?.textContent).not.toContain("$X^{+}")

    // 5. Minimalist WidgetSandboxFrame omits developer badges and shrinks height cleanly on resize
    const widgetParts = parseV4StreamIncremental(
      '```widget\n<!-- meta {"title":"矩阵实验","height":580,"libs":["echarts"]} -->\n<div id="a">hi</div>\n<script>console.log(1)</script>\n```',
      false,
    )
    const wp = widgetParts[0]
    expect(wp?.kind).toBe("widget")
    if (wp?.kind === "widget") {
      const wEl = mountJsx(<WidgetSandboxFrame part={wp} />)
      await act(async () => {
        await new Promise((r) => setTimeout(r, 80))
      })
      expect(wEl.textContent).toContain("矩阵实验")
      expect(wEl.textContent).not.toContain("沙箱隔离")
      expect(wEl.textContent).not.toContain("ECharts")
      const iframe = wEl.querySelector("iframe") as HTMLIFrameElement | null
      expect(iframe?.getAttribute("sandbox")).toBe("allow-scripts")
      expect(iframe?.style.height).toBe("580px")
      act(() => {
        window.dispatchEvent(
          new MessageEvent("message", {
            source: iframe?.contentWindow ?? null,
            data: { type: "sn-sandbox-resize", widgetId: wp.id, height: 312 },
          }),
        )
      })
      expect(iframe?.style.height).toBe("312px")
    }
  })

  test("V2-4.7 regressions: Mermaid SVG sizing & dims, card title/BoundaryCard KaTeX+Markdown, ClarifyCard 4-opt symmetric grid", () => {
    // 1. sanitizeMermaidSvg strips Mermaid's cramped max-width inline style and records viewBox dims
    const rawMmd =
      '<svg id="m1" viewBox="0 0 380 960" style="max-width: 380px; background: transparent;" width="100%" height="960"><g><text>A</text></g></svg>'
    const safeSvg = sanitizeMermaidSvg(rawMmd)
    expect(safeSvg).not.toMatch(/max-width\s*:/i)
    expect(extractMermaidSvgDims(safeSvg)).toEqual({ width: 380, height: 960 })

    // 1b. healMermaidSyntax converts flowchart-style ID["label"] accidentally emitted inside stateDiagram-v2
    const brokenState = [
      "stateDiagram-v2",
      '    A["活动\\nActive"] --> PC["部分提交\\nPartially Committed"]',
      '    PC --> C["提交"]',
    ].join("\n")
    const healedState = healMermaidSyntax(brokenState)
    expect(healedState).toContain('state "活动 Active" as A')
    expect(healedState).toContain('state "部分提交 Partially Committed" as PC')
    expect(healedState).toContain("A --> PC")
    expect(healedState).not.toContain('A["')

    // 2. Quiz title & BoundaryCard bullets render KaTeX math and Markdown bold cleanly
    const cardsRaw = [
      "```spec",
      JSON.stringify({
        type: "Quiz",
        props: {
          title: "随堂自测：$m:n$ 与 $1:n$ 转换",
          questions: [
            {
              id: "q1",
              questionType: "single",
              prompt: "$m:n$ 联系怎么转？",
              options: [
                { id: "A", text: "独立成表" },
                { id: "B", text: "并入一端" },
              ],
              correctOptionId: "A",
              explanation: "$m:n$ 必须独立建表，$1:n$ 才可并入多端。",
            },
          ],
        },
      }),
      "```",
      "",
      "```spec",
      JSON.stringify({
        type: "BoundaryCard",
        props: {
          title: "等价无穷小替换边界 $\\alpha \\sim \\alpha‘$",
          premises: ["**乘除因子**：仅替换整体因子 $\\alpha \\sim \\alpha'$。"],
          failureBoundaries: ["加减相消：$(e^x - 1) - x$ 在 $x^k$ ($k \\ge 2$) 处失效。"],
          workarounds: ["改用 **Taylor 展开** 至 $x^2$ 阶。"],
        },
      }),
      "```",
      "",
      "```spec",
      JSON.stringify({
        type: "ClarifyCard",
        props: {
          title: "选择复习方向",
          question: "优先看哪块（含 $3NF$ 判定）？",
          options: [
            { id: "1", label: "选项1 $1:n$" },
            { id: "2", label: "选项2 $m:n$" },
            { id: "3", label: "选项3" },
            { id: "4", label: "选项4" },
          ],
        },
      }),
      "```",
    ].join("\n")

    const el = mountJsx(<V4MessageView rawText={cardsRaw} citationDisplay="hidden" />)
    const quizTitle = el.querySelector('[data-v4-component="Quiz"] .sn-v4-block-title')
    expect(quizTitle?.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(2)
    expect(quizTitle?.textContent).not.toContain("$m:n$")

    const boundary = el.querySelector('[data-v4-component="BoundaryCard"]')
    expect(boundary?.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(4)
    expect(boundary?.querySelector("strong")?.textContent).toBe("乘除因子")

    const clarifyOpts = el.querySelector(".sn-v4-clarify-options")
    expect(clarifyOpts?.getAttribute("data-option-count")).toBe("4")
    expect(clarifyOpts?.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(2)
  })
})
