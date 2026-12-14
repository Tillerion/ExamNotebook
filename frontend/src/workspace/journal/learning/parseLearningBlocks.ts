import type {
  ChartLearningBlock,
  ChartSeries,
  LearningAidKind,
  LearningBlock,
  LearningDataOrigin,
  QuizLearningBlock,
  QuizOption,
  QuizOptionId,
  SupplyDemandLearningBlock,
} from "./types"

const VALID_DATA_ORIGINS = new Set<LearningDataOrigin>(["course", "example"])
const QUIZ_OPTION_ORDER: readonly QuizOptionId[] = ["A", "B", "C", "D"]
const MAX_ABS_CHART_VALUE = 1_000_000_000

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function parseFiniteNumber(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return null
  }
  return value
}

function parseCitationIds(raw: unknown): string[] | null {
  if (!Array.isArray(raw) || raw.length > 5) return null
  const out: string[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    if (typeof item !== "string") return null
    const cleaned = item.trim()
    if (!cleaned || seen.has(cleaned)) return null
    seen.add(cleaned)
    out.push(cleaned)
  }
  return out
}

function parseChartBlock(raw: Record<string, unknown>): ChartLearningBlock | null {
  if (raw.chart_type !== "line" && raw.chart_type !== "bar") return null
  if (typeof raw.title !== "string" || !raw.title.trim()) return null
  if (
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as LearningDataOrigin)
  ) {
    return null
  }
  const citation_ids = parseCitationIds(raw.citation_ids)
  if (!citation_ids) return null
  if (raw.data_origin === "course" && citation_ids.length === 0) return null
  if (raw.data_origin === "example" && citation_ids.length > 0) return null

  const x_label = typeof raw.x_label === "string" ? raw.x_label.trim() : ""
  const y_label = typeof raw.y_label === "string" ? raw.y_label.trim() : ""
  const y_unit = typeof raw.y_unit === "string" ? raw.y_unit.trim() : ""
  const caption = typeof raw.caption === "string" ? raw.caption.trim() : ""

  if (!Array.isArray(raw.categories)) return null
  if (raw.categories.length < 2 || raw.categories.length > 12) return null
  const categories: string[] = []
  for (const item of raw.categories) {
    if (typeof item !== "string" || !item.trim()) return null
    categories.push(item.trim())
  }

  if (!Array.isArray(raw.series)) return null
  if (raw.series.length < 1 || raw.series.length > 3) return null
  const series: ChartSeries[] = []
  const seenNames = new Set<string>()
  for (const item of raw.series) {
    if (!isPlainRecord(item)) return null
    if (typeof item.name !== "string" || !item.name.trim()) return null
    const name = item.name.trim()
    if (seenNames.has(name)) return null
    seenNames.add(name)
    if (!Array.isArray(item.values) || item.values.length !== categories.length) {
      return null
    }
    const values: number[] = []
    for (const val of item.values) {
      const num = parseFiniteNumber(val)
      if (num === null || Math.abs(num) > MAX_ABS_CHART_VALUE) return null
      values.push(num)
    }
    series.push({ name, values })
  }

  return {
    kind: "chart",
    chart_type: raw.chart_type,
    title: raw.title.trim(),
    data_origin: raw.data_origin as LearningDataOrigin,
    citation_ids,
    x_label,
    y_label,
    y_unit,
    categories,
    series,
    caption,
  }
}

function parseSupplyDemandBlock(
  raw: Record<string, unknown>,
): SupplyDemandLearningBlock | null {
  if (typeof raw.title !== "string" || !raw.title.trim()) return null
  if (
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as LearningDataOrigin)
  ) {
    return null
  }
  const citation_ids = parseCitationIds(raw.citation_ids)
  if (!citation_ids) return null
  if (raw.data_origin === "course" && citation_ids.length === 0) return null
  if (raw.data_origin === "example" && citation_ids.length > 0) return null

  if (!isPlainRecord(raw.params)) return null
  const a = parseFiniteNumber(raw.params.demand_intercept)
  const b = parseFiniteNumber(raw.params.demand_slope)
  const c = parseFiniteNumber(raw.params.supply_intercept)
  const d = parseFiniteNumber(raw.params.supply_slope)
  if (
    a === null ||
    !Number.isInteger(a) ||
    a < 0 ||
    a > 160 ||
    c === null ||
    !Number.isInteger(c) ||
    c < 0 ||
    c > 160 ||
    b === null ||
    b < 0.5 ||
    b > 8 ||
    d === null ||
    d < 0.5 ||
    d > 8
  ) {
    return null
  }

  const caption = typeof raw.caption === "string" ? raw.caption.trim() : ""

  return {
    kind: "supply_demand",
    title: raw.title.trim(),
    data_origin: raw.data_origin as LearningDataOrigin,
    citation_ids,
    params: {
      demand_intercept: a,
      demand_slope: b,
      supply_intercept: c,
      supply_slope: d,
    },
    caption,
  }
}

function parseQuizBlock(raw: Record<string, unknown>): QuizLearningBlock | null {
  if (typeof raw.title !== "string" || !raw.title.trim()) return null
  if (typeof raw.prompt !== "string" || !raw.prompt.trim()) return null
  if (typeof raw.explanation !== "string" || !raw.explanation.trim()) return null
  const citation_ids = parseCitationIds(raw.citation_ids)
  if (!citation_ids) return null

  if (!Array.isArray(raw.options)) return null
  if (raw.options.length < 2 || raw.options.length > 4) return null
  const options: QuizOption[] = []
  for (let i = 0; i < raw.options.length; i += 1) {
    const item = raw.options[i]
    if (!isPlainRecord(item)) return null
    const expectedId = QUIZ_OPTION_ORDER[i]
    if (item.id !== expectedId) return null
    if (typeof item.text !== "string" || !item.text.trim()) return null
    options.push({ id: expectedId, text: item.text.trim() })
  }

  if (
    typeof raw.correct_option_id !== "string" ||
    !options.some((opt) => opt.id === raw.correct_option_id)
  ) {
    return null
  }

  return {
    kind: "quiz",
    title: raw.title.trim(),
    prompt: raw.prompt.trim(),
    options,
    correct_option_id: raw.correct_option_id as QuizOptionId,
    explanation: raw.explanation.trim(),
    citation_ids,
  }
}

export function parseLearningBlocks(raw: unknown): LearningBlock[] | undefined {
  if (!Array.isArray(raw) || raw.length === 0) {
    return undefined
  }
  const result: LearningBlock[] = []
  const seenKinds = new Set<LearningAidKind>()

  for (const item of raw) {
    if (!isPlainRecord(item)) continue
    let parsed: LearningBlock | null = null
    if (item.kind === "chart") {
      parsed = parseChartBlock(item)
    } else if (item.kind === "supply_demand") {
      parsed = parseSupplyDemandBlock(item)
    } else if (item.kind === "quiz") {
      parsed = parseQuizBlock(item)
    }
    if (!parsed || seenKinds.has(parsed.kind)) continue
    seenKinds.add(parsed.kind)
    result.push(parsed)
  }

  return result.length > 0 ? result : undefined
}
