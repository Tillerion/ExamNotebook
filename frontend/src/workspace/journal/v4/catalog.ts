import type { ComputedFunction } from "@json-render/core"
import { schema } from "@json-render/react"
import { z } from "zod"
import { evaluateSafeExpr } from "../rich/safeExpr"

const DataOriginEnum = z.enum(["course", "derived", "example"])

export const QuizOptionSchema = z.object({
  id: z.string(),
  text: z.string(),
})

export const QuizQuestionSchema = z.object({
  id: z.string(),
  questionType: z.enum(["single", "multiple", "true_false", "numeric"]).optional(),
  prompt: z.string(),
  options: z.array(QuizOptionSchema).optional(),
  correctOptionId: z.string().optional(),
  correctOptionIds: z.array(z.string()).optional(),
  numericAnswer: z.number().optional(),
  numericTolerance: z.number().optional(),
  numericUnit: z.string().optional(),
  explanation: z.string(),
  knowledgeTag: z.string().optional(),
})

export type V4QuizQuestion = z.infer<typeof QuizQuestionSchema>

export const studyCatalog = schema.createCatalog({
  components: {
    Stack: {
      props: z.object({
        direction: z.enum(["vertical", "horizontal"]).optional(),
        gap: z.enum(["sm", "md", "lg"]).optional(),
        align: z.enum(["start", "center", "stretch"]).optional(),
        wrap: z.boolean().optional(),
      }),
      slots: ["default"],
      description: "纵向或横向排布容器",
    },
    Grid: {
      props: z.object({
        columns: z.number().optional(),
        minItemWidth: z.number().optional(),
        gap: z.enum(["sm", "md", "lg"]).optional(),
      }),
      slots: ["default"],
      description: "自适应多列网格布局容器",
    },
    Tabs: {
      props: z.object({
        tabs: z.array(z.object({ id: z.string(), label: z.string() })),
        value: z.string().optional(),
        defaultTab: z.string().optional(),
      }),
      slots: ["default"],
      description: "选项卡容器，与 TabPanel 配合切换多个视图",
    },
    TabPanel: {
      props: z.object({
        id: z.string(),
        label: z.string().optional(),
      }),
      slots: ["default"],
      description: "Tabs 下的单个子面板",
    },
    Accordion: {
      props: z.object({
        items: z.array(
          z.object({
            id: z.string(),
            title: z.string(),
            content: z.string(),
            defaultOpen: z.boolean().optional(),
          }),
        ),
        allowMultiple: z.boolean().optional(),
      }),
      slots: [],
      description: "可折叠手风琴面板（适合折叠考场最优解或拓展补充）",
    },
    Callout: {
      props: z.object({
        tone: z.enum(["info", "tip", "warn", "key"]).optional(),
        title: z.string().optional(),
        content: z.string(),
      }),
      slots: [],
      description: "重点提示、注意事项或结论强调块",
    },
    Timeline: {
      props: z.object({
        title: z.string().optional(),
        items: z.array(
          z.object({
            title: z.string(),
            badge: z.string().optional(),
            detail: z.string().optional(),
            status: z.enum(["done", "active", "upcoming"]).optional(),
          }),
        ),
      }),
      slots: [],
      description: "有序步骤、算法过程或历史时间线",
    },
    Separator: {
      props: z.object({
        label: z.string().optional(),
      }),
      slots: [],
      description: "轻量分割线",
    },
    Chart: {
      props: z.object({
        title: z.string(),
        chartType: z.enum(["line", "bar", "stacked_bar", "area", "scatter", "pie"]),
        categories: z.array(z.string()),
        series: z.array(
          z.object({
            name: z.string(),
            values: z.array(z.number()),
            type: z.enum(["line", "bar", "area", "scatter"]).optional(),
            color: z.string().optional(),
          }),
        ),
        xLabel: z.string().optional(),
        yLabel: z.string().optional(),
        yUnit: z.string().optional(),
        height: z.number().optional(),
        caption: z.string().optional(),
        dataOrigin: DataOriginEnum.optional(),
      }),
      slots: [],
      description: "基于 ECharts 的统计图表（折线、柱状、堆叠、面积、散点、饼图）",
    },
    DataTable: {
      props: z.object({
        title: z.string().optional(),
        columns: z.array(
          z.object({
            label: z.string(),
            unit: z.string().optional(),
            align: z.enum(["left", "center", "right"]).optional(),
            numeric: z.boolean().optional(),
          }),
        ),
        rows: z.array(z.array(z.union([z.string(), z.number()]))),
        searchable: z.boolean().optional(),
        defaultSortCol: z.number().nullable().optional(),
        defaultSortDir: z.enum(["asc", "desc"]).optional(),
        caption: z.string().optional(),
      }),
      slots: [],
      description: "支持搜索和列排序的数据对比表",
    },
    MetricRow: {
      props: z.object({
        title: z.string().optional(),
        items: z.array(
          z.object({
            label: z.string(),
            value: z.union([z.string(), z.number()]),
            unit: z.string().optional(),
            delta: z.string().optional(),
            trend: z.enum(["up", "down", "flat"]).optional(),
            note: z.string().optional(),
          }),
        ),
      }),
      slots: [],
      description: "联动关键指标卡片行",
    },
    CoordinatePlot: {
      props: z.object({
        title: z.string(),
        xLabel: z.string().optional(),
        yLabel: z.string().optional(),
        xMin: z.number().optional(),
        xMax: z.number().optional(),
        yMin: z.number().optional(),
        yMax: z.number().optional(),
        params: z.record(z.string(), z.number()).optional(),
        curves: z.array(
          z.object({
            name: z.string(),
            shortLabel: z.string().optional(),
            expr: z.string(),
            xFromExpr: z.string().optional(),
            xToExpr: z.string().optional(),
            style: z.enum(["solid", "dashed"]).optional(),
            tone: z.enum(["primary", "secondary", "tertiary"]).optional(),
            color: z.string().optional(),
          }),
        ),
        shadedRegions: z
          .array(
            z.object({
              label: z.string(),
              topExpr: z.string(),
              bottomExpr: z.string(),
              xFromExpr: z.string(),
              xToExpr: z.string(),
              tone: z.enum(["accent", "warm", "muted"]).optional(),
            }),
          )
          .optional(),
        keyPoints: z
          .array(
            z.object({
              label: z.string(),
              xExpr: z.string(),
              yExpr: z.string(),
              marker: z.boolean().optional(),
            }),
          )
          .optional(),
        summaryFormula: z.string().optional(),
        caption: z.string().optional(),
      }),
      slots: [],
      description: "绑定共享状态的解析函数坐标系、阴影区域与交点动态绘图",
    },
    MermaidDiagram: {
      props: z.object({
        title: z.string().optional(),
        chart: z.string(),
        caption: z.string().optional(),
      }),
      slots: [],
      description: "本地离线 Mermaid 结构图（流程图、ER 图、时序图、状态机、类图、甘特图）",
    },
    Slider: {
      props: z.object({
        label: z.string(),
        min: z.number(),
        max: z.number(),
        step: z.number().optional(),
        value: z.number().optional(),
        unit: z.string().optional(),
      }),
      slots: [],
      description: "滑动参数调节控件（推荐通过 $bindState 绑定共享状态）",
    },
    NumberInput: {
      props: z.object({
        label: z.string(),
        min: z.number().optional(),
        max: z.number().optional(),
        step: z.number().optional(),
        value: z.number().optional(),
        unit: z.string().optional(),
      }),
      slots: [],
      description: "精确数值输入框",
    },
    Select: {
      props: z.object({
        label: z.string(),
        options: z.array(z.object({ value: z.string(), label: z.string() })),
        value: z.string().optional(),
      }),
      slots: [],
      description: "下拉选项控件",
    },
    Toggle: {
      props: z.object({
        label: z.string(),
        description: z.string().optional(),
        checked: z.boolean().optional(),
      }),
      slots: [],
      description: "布尔开关控件",
    },
    Button: {
      props: z.object({
        label: z.string(),
        variant: z.enum(["primary", "secondary", "ghost"]).optional(),
        disabled: z.boolean().optional(),
      }),
      slots: [],
      description: "操作按钮（触发 setState 或 askFollowUp）",
    },
    Formula: {
      props: z.object({
        expression: z.string(),
        displayMode: z.boolean().optional(),
        label: z.string().optional(),
        note: z.string().optional(),
      }),
      slots: [],
      description: "支持动态模板插值的 KaTeX 公式展示块",
    },
    Quiz: {
      props: z.object({
        title: z.string().optional(),
        statePath: z.string().optional(),
        questions: z.array(QuizQuestionSchema),
      }),
      slots: [],
      description: "本地可评分随堂测验（单选/多选/判断/数值容差），支持错题汇总与追问",
    },
    Flashcards: {
      props: z.object({
        title: z.string().optional(),
        statePath: z.string().optional(),
        cards: z.array(
          z.object({
            id: z.string().optional(),
            front: z.string(),
            back: z.string(),
            hint: z.string().optional(),
            tag: z.string().optional(),
          }),
        ),
      }),
      slots: [],
      description: "3D 翻面记忆闪卡组",
    },
    SourceFigure: {
      props: z.object({
        title: z.string().optional(),
        citationId: z.string(),
        caption: z.string().optional(),
      }),
      slots: [],
      description: "回跳并展示课程原件插图",
    },
    StepScaffold: {
      props: z.object({
        title: z.string().optional(),
        problemContext: z.string().optional(),
        statePath: z.string().optional(),
        steps: z.array(
          z.object({
            title: z.string(),
            hint: z.string().optional(),
            prompt: z.string().optional(),
            content: z.string(),
            formula: z.string().optional(),
          }),
        ),
      }),
      slots: [],
      description: "初学者渐进分步脚手架，按步点击揭晓动机、条件与推导，防止一步剧透",
    },
    BoundaryCard: {
      props: z.object({
        title: z.string(),
        concept: z.string().optional(),
        taxonomy: z
          .array(
            z.object({
              category: z.string(),
              criterion: z.string().optional(),
              whenToUse: z.string().optional(),
              highlight: z.boolean().optional(),
            }),
          )
          .optional(),
        premises: z.array(z.string()).optional(),
        failureBoundaries: z.array(z.string()).optional(),
        workarounds: z.array(z.string()).optional(),
        compact: z.boolean().optional(),
      }),
      slots: [],
      description: "原理与边界卡：清晰交代全集分类定位、适用前提、失效边界与变通改法",
    },
    ClarifyCard: {
      props: z.object({
        title: z.string().optional(),
        question: z.string(),
        statePath: z.string().optional(),
        options: z.array(
          z.object({
            id: z.string(),
            label: z.string(),
            description: z.string().optional(),
            prompt: z.string().optional(),
          }),
        ),
        allowCustomInput: z.boolean().optional(),
      }),
      slots: [],
      description: "轻量主动澄清选择卡，帮初学者将模糊提问迅速具象化",
    },
  },
  actions: {
    setState: {
      params: z.object({
        statePath: z.string(),
        value: z.unknown(),
      }),
      description: "更新消息级共享状态指定路径",
    },
    askFollowUp: {
      params: z.object({
        prompt: z.string(),
      }),
      description: "用户点击后触发追问文本填入或发送",
    },
    selectClarify: {
      params: z.object({
        optionId: z.string().optional(),
        label: z.string(),
        prompt: z.string().optional(),
      }),
      description: "选择澄清卡上的高信息量选项",
    },
    openCitation: {
      params: z.object({
        citationId: z.string(),
      }),
      description: "定位并打开对应课程引用来源",
    },
  },
})

function firstNonEmptyString(...values: unknown[]): string {
  for (const val of values) {
    if (typeof val === "string" && val.trim()) return val.trim()
  }
  return ""
}

function resolveOptionIdCandidate(
  raw: unknown,
  options: Array<{ id: string; text: string }>,
): string | undefined {
  if (typeof raw === "boolean") {
    return raw ? options[0]?.id ?? "T" : options[1]?.id ?? "F"
  }
  if (typeof raw !== "string") return undefined
  const trimmed = raw.trim()
  if (!trimmed) return undefined
  const exact = options.find((o) => o.id === trimmed)
  if (exact) return exact.id
  const ci = options.find((o) => o.id.toLowerCase() === trimmed.toLowerCase())
  if (ci) return ci.id
  const byText = options.find((o) => o.text === trimmed)
  if (byText) return byText.id
  const leading = /^([A-H])(?:\b|[.、:：)\s])/i.exec(trimmed)
  if (leading) {
    const leadMatch = options.find((o) => o.id.toLowerCase() === leading[1].toLowerCase())
    if (leadMatch) return leadMatch.id
  }
  return trimmed
}

export function normalizeV4QuizQuestion(raw: unknown, idx = 0): V4QuizQuestion {
  const rec = (raw && typeof raw === "object" ? raw : {}) as Record<string, unknown>
  const id = firstNonEmptyString(rec.id, rec.qid) || `q${idx + 1}`
  const prompt = firstNonEmptyString(rec.prompt, rec.question, rec.stem, rec.text, rec.title)

  const rawOptions = Array.isArray(rec.options)
    ? rec.options
    : Array.isArray(rec.choices)
      ? rec.choices
      : []
  let options: Array<{ id: string; text: string }> = rawOptions
    .map((opt, optIdx) => {
      if (typeof opt === "string") {
        const trimmed = opt.trim()
        const m = /^([A-H])[.、:：)\s]+([\s\S]+)$/i.exec(trimmed)
        if (m) {
          return { id: m[1].toUpperCase(), text: m[2].trim() }
        }
        return { id: String.fromCharCode(65 + optIdx), text: trimmed }
      }
      if (opt && typeof opt === "object") {
        const o = opt as Record<string, unknown>
        const optId =
          firstNonEmptyString(o.id, o.key, o.code) || String.fromCharCode(65 + optIdx)
        const optText = firstNonEmptyString(o.text, o.label, o.content, o.title, o.value)
        return { id: optId, text: optText || optId }
      }
      return null
    })
    .filter((item): item is { id: string; text: string } => item !== null)

  const rawNumeric = rec.numericAnswer ?? rec.numeric_answer
  const numericAnswer =
    typeof rawNumeric === "number" && Number.isFinite(rawNumeric)
      ? rawNumeric
      : typeof rawNumeric === "string" && rawNumeric.trim() && Number.isFinite(Number(rawNumeric))
        ? Number(rawNumeric)
        : undefined
  const rawTol = rec.numericTolerance ?? rec.numeric_tolerance
  const numericTolerance =
    typeof rawTol === "number" && Number.isFinite(rawTol) ? rawTol : undefined
  const numericUnit = firstNonEmptyString(rec.numericUnit, rec.numeric_unit) || undefined

  const rawSingle =
    rec.correctOptionId ??
    rec.correct_option_id ??
    rec.answer ??
    rec.correct ??
    rec.correctAnswer ??
    rec.correct_answer
  const rawMulti =
    rec.correctOptionIds ??
    rec.correct_option_ids ??
    rec.answers ??
    (Array.isArray(rawSingle) ? rawSingle : undefined)

  const explicitType =
    rec.questionType === "single" ||
    rec.questionType === "multiple" ||
    rec.questionType === "true_false" ||
    rec.questionType === "numeric"
      ? rec.questionType
      : undefined

  let questionType: "single" | "multiple" | "true_false" | "numeric"
  if (explicitType) {
    questionType = explicitType
  } else if (numericAnswer !== undefined) {
    questionType = "numeric"
  } else if (Array.isArray(rawMulti) && rawMulti.length > 1) {
    questionType = "multiple"
  } else if (typeof rawSingle === "boolean") {
    questionType = "true_false"
  } else {
    questionType = "single"
  }

  if (questionType === "true_false" && options.length === 0) {
    options = [
      { id: "T", text: "正确" },
      { id: "F", text: "错误" },
    ]
  }

  const correctOptionIds = Array.isArray(rawMulti)
    ? rawMulti
        .map((item) => resolveOptionIdCandidate(item, options))
        .filter((item): item is string => Boolean(item))
    : undefined

  const correctOptionId =
    questionType !== "multiple"
      ? resolveOptionIdCandidate(
          Array.isArray(rawSingle) ? rawSingle[0] : rawSingle,
          options,
        ) ?? correctOptionIds?.[0]
      : undefined

  const explanation = firstNonEmptyString(
    rec.explanation,
    rec.analysis,
    rec.rationale,
    rec.reason,
    rec.note,
  )
  const knowledgeTag =
    firstNonEmptyString(rec.knowledgeTag, rec.knowledge_tag, rec.tag, rec.topic) || undefined

  return {
    id,
    questionType,
    prompt,
    options: options.length > 0 ? options : undefined,
    correctOptionId,
    correctOptionIds,
    numericAnswer,
    numericTolerance,
    numericUnit,
    explanation,
    knowledgeTag,
  }
}

export function gradeV4QuizQuestion(
  rawQuestion: V4QuizQuestion,
  rawAnswer: string | string[] | undefined,
): boolean {
  const q = normalizeV4QuizQuestion(rawQuestion)
  if (q.questionType === "multiple") {
    const selected = Array.isArray(rawAnswer)
      ? [...new Set(rawAnswer)].sort()
      : typeof rawAnswer === "string" && rawAnswer.trim()
        ? rawAnswer
            .split(",")
            .map((s) => s.trim())
            .filter(Boolean)
            .sort()
        : []
    const expected = [...new Set(q.correctOptionIds ?? [])].sort()
    return (
      expected.length > 0 &&
      selected.length === expected.length &&
      selected.every((v, idx) => v === expected[idx])
    )
  }

  const ans = (Array.isArray(rawAnswer) ? rawAnswer[0] ?? "" : rawAnswer ?? "").trim()
  if (!ans) return false

  if (q.questionType === "numeric") {
    if (typeof q.numericAnswer !== "number" || !Number.isFinite(q.numericAnswer)) {
      return false
    }
    const numberText =
      q.numericUnit && ans.endsWith(q.numericUnit)
        ? ans.slice(0, -q.numericUnit.length).trim()
        : ans
    const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i
    const grouped = /^[+-]?\d{1,3}(?:[,，]\d{3})+(?:\.\d+)?$/
    if (!decimal.test(numberText) && !grouped.test(numberText)) return false
    const val = Number(numberText.replace(/[,，]/g, ""))
    if (!Number.isFinite(val)) return false
    return Math.abs(val - q.numericAnswer) <= Math.max(0, q.numericTolerance ?? 0.01) + 1e-9
  }

  return (
    Boolean(q.correctOptionId) &&
    ans.toLowerCase() === (q.correctOptionId ?? "").toLowerCase()
  )
}

export const v4ComputedFunctions: Record<string, ComputedFunction> = {
  evalMath: (args) => {
    const expr = typeof args.expr === "string" ? args.expr : ""
    if (!expr) return args.fallback ?? null
    const env: Record<string, number> = {}
    for (const [key, val] of Object.entries(args)) {
      if (key === "expr" || key === "precision" || key === "fallback" || key === "unit") {
        continue
      }
      if (typeof val === "number" && Number.isFinite(val)) {
        env[key] = val
      } else if (typeof val === "string" && val.trim() !== "") {
        const parsed = Number(val)
        if (Number.isFinite(parsed)) env[key] = parsed
      }
    }
    const result = evaluateSafeExpr(expr, env)
    if (result === null) return args.fallback ?? null
    if (typeof args.precision === "number" && Number.isFinite(args.precision)) {
      const p = Math.max(0, Math.min(6, Math.trunc(args.precision)))
      return Number(result.toFixed(p))
    }
    return result
  },

  formatNumber: (args) => {
    const raw = Number(args.value)
    if (!Number.isFinite(raw)) return typeof args.fallback === "string" ? args.fallback : "—"
    const precision =
      typeof args.precision === "number" && Number.isFinite(args.precision)
        ? Math.max(0, Math.min(6, Math.trunc(args.precision)))
        : 2
    const scaled = args.percent ? raw * 100 : raw
    const text = scaled.toFixed(precision).replace(/\.00$/, (m) => (precision === 2 ? "" : m))
    const suffix = args.percent ? "%" : typeof args.unit === "string" ? args.unit : ""
    return `${text}${suffix}`
  },

  gradeQuiz: (args) => {
    const questions = Array.isArray(args.questions)
      ? args.questions.map((raw, idx) => normalizeV4QuizQuestion(raw, idx))
      : []
    const answers =
      args.answers && typeof args.answers === "object"
        ? (args.answers as Record<string, string | string[]>)
        : {}
    let correctCount = 0
    const wrongIds: string[] = []
    for (const q of questions) {
      if (gradeV4QuizQuestion(q, answers[q.id])) {
        correctCount += 1
      } else {
        wrongIds.push(q.id)
      }
    }
    const total = questions.length
    const scorePct = total > 0 ? Math.round((correctCount / total) * 100) : 0
    return { correctCount, total, scorePct, wrongIds }
  },
}
