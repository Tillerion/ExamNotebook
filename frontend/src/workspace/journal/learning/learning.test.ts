import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, test } from "vitest"
import { parseHistoryMessageContent } from "../turnStream"
import {
  areLearningAidPreferencesEqual,
  buildTurnLearningAidRequest,
  computeChartYDomain,
  DEFAULT_LEARNING_AID_PREFERENCES,
  formatChartValue,
  LEARNING_AID_PREFS_STORAGE_KEY,
  LearningAidComposerControls,
  LearningAidSettingsSection,
  LearningBlocksView,
  LearningChartBlock,
  LearningQuizBlock,
  LearningSupplyDemandBlock,
  loadLearningAidPreferences,
  parseLearningBlocks,
  sanitizeLearningAidPreferences,
  saveLearningAidPreferences,
} from "./index"
import type {
  ChartLearningBlock,
  LearningAidKind,
  QuizLearningBlock,
  SupplyDemandLearningBlock,
} from "./types"

const SAMPLE_CHART: ChartLearningBlock = {
  kind: "chart",
  chart_type: "line",
  title: "价格与供需数量对照",
  data_origin: "course",
  citation_ids: ["S1"],
  x_label: "价格",
  y_label: "数量",
  y_unit: "件",
  categories: ["10元", "20元", "30元"],
  series: [
    { name: "需求量", values: [80, 60, 40] },
    { name: "供给量", values: [40, 60, 80] },
  ],
  caption: "价格 20 元处供需相等。",
}

const SAMPLE_BAR_EXAMPLE: ChartLearningBlock = {
  kind: "chart",
  chart_type: "bar",
  title: "各阶段产出示例",
  data_origin: "example",
  citation_ids: [],
  x_label: "阶段",
  y_label: "产出",
  y_unit: "",
  categories: ["一期", "二期", "三期"],
  series: [{ name: "示例值", values: [12, 24, 18] }],
  caption: "用于演示柱状图比较。",
}

const SAMPLE_SIM: SupplyDemandLearningBlock = {
  kind: "supply_demand",
  title: "供需均衡参数演示",
  data_origin: "example",
  citation_ids: [],
  params: {
    demand_intercept: 100,
    demand_slope: 2,
    supply_intercept: 20,
    supply_slope: 2,
  },
  caption: "移动截距观察交点移动。",
}

const SAMPLE_QUIZ: QuizLearningBlock = {
  kind: "quiz",
  title: "随堂小测：市场均衡",
  prompt: "当需求曲线向右移动且供给不变时，均衡点如何变化？",
  options: [
    { id: "A", text: "均衡价格上升、均衡数量增加" },
    { id: "B", text: "均衡价格下降、均衡数量减少" },
    { id: "C", text: "均衡价格不变、均衡数量增加" },
  ],
  correct_option_id: "A",
  explanation: "需求增加使需求曲线右移，沿向上倾斜的供给曲线移动，价量同升。",
  citation_ids: ["S1"],
}

describe("learning aid preferences persistence and turn intent building", () => {
  test("hides course-specific generation and sanitizes legacy preferences", () => {
    expect(DEFAULT_LEARNING_AID_PREFERENCES).toEqual({
      chart: "manual",
      supply_demand: "disabled",
      quiz: "manual",
    })
    expect(sanitizeLearningAidPreferences(null)).toEqual(
      DEFAULT_LEARNING_AID_PREFERENCES,
    )
    expect(
      sanitizeLearningAidPreferences({
        chart: "auto",
        supply_demand: "invalid_mode",
        quiz: "disabled",
      }),
    ).toEqual({
      chart: "auto",
      supply_demand: "disabled",
      quiz: "disabled",
    })

    const map = new Map<string, string>()
    const memStorage = {
      getItem: (key: string) => map.get(key) ?? null,
      setItem: (key: string, value: string) => {
        map.set(key, value)
      },
    }
    map.set(LEARNING_AID_PREFS_STORAGE_KEY, "{broken-json")
    expect(loadLearningAidPreferences(memStorage)).toEqual(
      DEFAULT_LEARNING_AID_PREFERENCES,
    )

    const saved = saveLearningAidPreferences(
      { chart: "disabled", supply_demand: "auto", quiz: "manual" },
      memStorage,
    )
    expect(saved).toEqual({
      chart: "disabled",
      supply_demand: "disabled",
      quiz: "manual",
    })
    expect(loadLearningAidPreferences(memStorage)).toEqual(saved)
    expect(
      areLearningAidPreferencesEqual(saved, DEFAULT_LEARNING_AID_PREFERENCES),
    ).toBe(false)
  })

  test("builds no supply-demand request even with a legacy override", () => {
    // All manual, none triggered -> undefined (preserves bare legacy payload)
    expect(
      buildTurnLearningAidRequest(
        DEFAULT_LEARNING_AID_PREFERENCES,
        new Set<LearningAidKind>(),
      ),
    ).toBeUndefined()

    // All disabled even with stale trigger -> undefined
    expect(
      buildTurnLearningAidRequest(
        { chart: "disabled", supply_demand: "disabled", quiz: "disabled" },
        new Set<LearningAidKind>(["chart", "quiz"]),
      ),
    ).toBeUndefined()

    // Mixed modes: manual trigger -> requested; auto -> auto; disabled -> omitted
    expect(
      buildTurnLearningAidRequest(
        { chart: "manual", supply_demand: "auto", quiz: "auto" },
        new Set<LearningAidKind>(["chart", "supply_demand"]),
      ),
    ).toEqual({
      requested: ["chart"],
      auto: ["quiz"],
    })
  })
})

describe("defensive learning block parsing and chart geometry", () => {
  test("parses valid blocks, deduplicates kinds, and rejects malformed or out-of-bounds items", () => {
    const parsed = parseLearningBlocks([
      SAMPLE_CHART,
      { ...SAMPLE_CHART, title: "重复图表应被丢弃" },
      SAMPLE_SIM,
      SAMPLE_QUIZ,
    ])
    expect(parsed?.map((b) => b.kind)).toEqual([
      "chart",
      "supply_demand",
      "quiz",
    ])

    // Rejects NaN, series mismatch, bad bounds, missing course citation, example with citation, non-sequential quiz
    expect(
      parseLearningBlocks([
        {
          ...SAMPLE_CHART,
          series: [{ name: "坏数", values: [Number.NaN, 1, 2] }],
        },
        {
          ...SAMPLE_CHART,
          data_origin: "course",
          citation_ids: [],
        },
        {
          ...SAMPLE_BAR_EXAMPLE,
          citation_ids: ["S1"],
        },
        {
          ...SAMPLE_SIM,
          params: {
            demand_intercept: 250,
            demand_slope: 2,
            supply_intercept: 20,
            supply_slope: 2,
          },
        },
        {
          ...SAMPLE_QUIZ,
          options: [
            { id: "A", text: "1" },
            { id: "C", text: "2" },
          ],
          correct_option_id: "A",
        },
      ]),
    ).toBeUndefined()
  })

  test("parseHistoryMessageContent keeps bare v2 answers bare and hydrates valid learning_blocks", () => {
    const bare = parseHistoryMessageContent({
      schema_version: 2,
      mode: "sources_only",
      provider: "responses",
      parts: [{ origin: "course", markdown: "正文", citation_ids: ["S1"] }],
      citations: [
        {
          citation_id: "S1",
          source_id: "src-1",
          source_version: 1,
          index_version: 1,
          filename: "讲义.md",
          locator: { kind: "text", line_start: 1, line_end: 2 },
          excerpt: "摘录",
          origin: "course",
        },
      ],
    })
    expect(bare.kind).toBe("v2")
    if (bare.kind === "v2") {
      expect(bare.answer.learning_blocks).toBeUndefined()
    }

    const withBlocks = parseHistoryMessageContent({
      schema_version: 2,
      mode: "mixed",
      provider: "responses",
      parts: [{ origin: "course", markdown: "正文", citation_ids: ["S1"] }],
      citations: [
        {
          citation_id: "S1",
          source_id: "src-1",
          source_version: 1,
          index_version: 1,
          filename: "讲义.md",
          locator: { kind: "text", line_start: 1, line_end: 2 },
          excerpt: "摘录",
          origin: "course",
        },
      ],
      learning_blocks: [SAMPLE_CHART, SAMPLE_QUIZ],
    })
    expect(withBlocks.kind).toBe("v2")
    if (withBlocks.kind === "v2") {
      expect(withBlocks.answer.learning_blocks?.map((b) => b.kind)).toEqual([
        "chart",
        "quiz",
      ])
    }
  })

  test("computeChartYDomain produces finite ticks including zero baseline for bar charts", () => {
    const barDomain = computeChartYDomain(SAMPLE_BAR_EXAMPLE.series, "bar")
    expect(barDomain.min).toBe(0)
    expect(barDomain.max).toBeGreaterThanOrEqual(24)
    expect(barDomain.ticks.length).toBeGreaterThanOrEqual(3)

    const flatDomain = computeChartYDomain(
      [{ name: "常值", values: [0, 0, 0] }],
      "line",
    )
    expect(flatDomain.max).toBeGreaterThan(flatDomain.min)
    expect(formatChartValue(12500)).toBe("12.5k")
    expect(formatChartValue(20.25)).toBe("20.25")
  })
})

describe("learning components SSR rendering and XSS safety", () => {
  test("renders SVG line/bar charts, supply/demand wrapper, quiz, and controls without raw HTML execution", () => {
    const lineHtml = renderToStaticMarkup(
      createElement(LearningChartBlock, { block: SAMPLE_CHART }),
    )
    expect(lineHtml).toContain("<svg")
    expect(lineHtml).toContain("价格与供需数量对照")
    expect(lineHtml).toContain("课程数据")
    expect(lineHtml).toContain("折线图")

    const barHtml = renderToStaticMarkup(
      createElement(LearningChartBlock, { block: SAMPLE_BAR_EXAMPLE }),
    )
    expect(barHtml).toContain("<rect")
    expect(barHtml).toContain("示例数据")
    expect(barHtml).toContain("示例数据（非课程原值）")

    const simHtml = renderToStaticMarkup(
      createElement(LearningSupplyDemandBlock, { block: SAMPLE_SIM }),
    )
    expect(simHtml).toContain("供需均衡参数演示")
    expect(simHtml).toContain("示例参数")
    expect(simHtml).toContain("示例参数（非课程原值）")

    const quizHtml = renderToStaticMarkup(
      createElement(LearningQuizBlock, { block: SAMPLE_QUIZ }),
    )
    expect(quizHtml).toContain("随堂小测：市场均衡")
    expect(quizHtml).toContain("提交作答")
    // Explanation and answer verdict must NOT leak before submission
    expect(quizHtml).not.toContain("回答正确")
    expect(quizHtml).not.toContain(SAMPLE_QUIZ.explanation)

    // Escapes plain text safely if untrusted angle brackets appear
    const safeHtml = renderToStaticMarkup(
      createElement(LearningBlocksView, {
        messageId: "m-1",
        blocks: [{ ...SAMPLE_QUIZ, title: "检查 P < 20 & <script>" }],
        citationsById: new Map(),
      }),
    )
    expect(safeHtml).not.toContain("<script>")
    expect(safeHtml).toContain("&lt;script&gt;")

    const controlsHtml = renderToStaticMarkup(
      createElement(LearningAidComposerControls, {
        savedDefaults: DEFAULT_LEARNING_AID_PREFERENCES,
        effectiveModes: DEFAULT_LEARNING_AID_PREFERENCES,
        manualTriggers: new Set<LearningAidKind>(["chart"]),
        provider: "responses",
        panelOpen: true,
        onTogglePanel: () => {},
        onToggleManualTrigger: () => {},
        onChangeConversationMode: () => {},
        onResetConversationModes: () => {},
        onSaveAsDefault: () => {},
      }),
    )
    expect(controlsHtml).toContain("学习辅助")
    expect(controlsHtml).toContain("保存为默认")
    expect(controlsHtml).toContain("SVG 图表")
    expect(controlsHtml).not.toContain("供需演示")
    expect(controlsHtml).toContain("随堂小测")

    const settingsHtml = renderToStaticMarkup(
      createElement(LearningAidSettingsSection),
    )
    expect(settingsHtml).toContain("默认学习辅助模式")
  })
})
