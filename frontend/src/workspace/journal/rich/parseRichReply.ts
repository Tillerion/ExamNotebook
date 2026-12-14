import type {
  AnswerOrigin,
  ChartSeries,
  CitationSnapshot,
  ProviderName,
  QuizOption,
  QuizOptionId,
  TurnMode,
} from "../types"
import type {
  AnswerBlockV3,
  AnswerContentV3,
  AnswerUsage,
  ChartAnnotation,
  CoordinateAnnotation,
  CoordinateCurve,
  CoordinatePoint,
  CoordinateShadedRegion,
  DataOriginV3,
  DataTableColumn,
  DataTableRichBlock,
  DiagramRichBlock,
  ExtendedChartRichBlock,
  FlashcardItem,
  FlashcardsRichBlock,
  FlowchartEdge,
  FlowchartNode,
  GlossaryRichBlock,
  GlossaryTerm,
  InteractiveControl,
  InteractiveCurve,
  InteractiveLabRichBlock,
  InteractiveMetric,
  InteractivePoint,
  InteractiveShadedRegion,
  MarkdownBasisV3,
  MarkdownRichBlock,
  MetricCardItem,
  MetricCardsRichBlock,
  QuizRichBlock,
  QuizSetQuestion,
  QuizSetRichBlock,
  SourceImageRichBlock,
  SupplyDemandRichBlock,
} from "./types"

const VALID_MODES = new Set<TurnMode>(["sources_only", "mixed", "free"])
const VALID_PROVIDERS = new Set<ProviderName>(["offline", "responses", "hub"])
const VALID_ORIGINS = new Set<AnswerOrigin>(["course", "general", "demo", "insufficient"])
const VALID_DATA_ORIGINS = new Set<DataOriginV3>(["course", "derived", "example"])
const VALID_BASIS = new Set<MarkdownBasisV3>([
  "course_excerpt",
  "course_derived",
  "teaching_example",
])
const QUIZ_OPTION_ORDER: readonly QuizOptionId[] = ["A", "B", "C", "D"]

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function asFinite(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null
}

function parseCitationIds(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  const out: string[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    if (typeof item === "string" && item.trim() && !seen.has(item.trim())) {
      seen.add(item.trim())
      out.push(item.trim())
    }
  }
  return out
}

function parsePoint(raw: unknown): CoordinatePoint | null {
  if (!isRecord(raw)) return null
  const x = asFinite(raw.x)
  const y = asFinite(raw.y)
  if (x === null || y === null) return null
  return { x, y }
}

function parseMarkdownBlock(raw: Record<string, unknown>): MarkdownRichBlock | null {
  if (
    typeof raw.origin !== "string" ||
    !VALID_ORIGINS.has(raw.origin as AnswerOrigin) ||
    typeof raw.markdown !== "string" ||
    !raw.markdown.trim()
  ) {
    return null
  }
  const basis =
    typeof raw.basis === "string" && VALID_BASIS.has(raw.basis as MarkdownBasisV3)
      ? (raw.basis as MarkdownBasisV3)
      : null
  return {
    kind: "markdown",
    origin: raw.origin as AnswerOrigin,
    basis,
    markdown: raw.markdown,
    citation_ids: parseCitationIds(raw.citation_ids),
  }
}

function parseDiagramBlock(raw: Record<string, unknown>): DiagramRichBlock | null {
  if (raw.diagram_type !== "flowchart" && raw.diagram_type !== "coordinate") return null
  if (typeof raw.title !== "string" || !raw.title.trim()) return null
  if (
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3)
  ) {
    return null
  }

  const nodes: FlowchartNode[] = []
  if (Array.isArray(raw.nodes)) {
    for (const item of raw.nodes) {
      if (!isRecord(item) || typeof item.id !== "string" || typeof item.label !== "string") continue
      const id = item.id.trim()
      const label = item.label.trim()
      if (!id || !label) continue
      const tone =
        item.tone === "accent" || item.tone === "highlight" ? item.tone : "neutral"
      nodes.push({
        id,
        label,
        sublabel: typeof item.sublabel === "string" ? item.sublabel.trim() : "",
        tone,
      })
    }
  }

  const edges: FlowchartEdge[] = []
  if (Array.isArray(raw.edges)) {
    for (const item of raw.edges) {
      if (
        !isRecord(item) ||
        typeof item.from_id !== "string" ||
        typeof item.to_id !== "string"
      ) {
        continue
      }
      edges.push({
        from_id: item.from_id.trim(),
        to_id: item.to_id.trim(),
        label: typeof item.label === "string" ? item.label.trim() : "",
        style: item.style === "dashed" ? "dashed" : "solid",
      })
    }
  }

  const curves: CoordinateCurve[] = []
  if (Array.isArray(raw.curves)) {
    for (const item of raw.curves) {
      if (!isRecord(item) || typeof item.name !== "string" || !Array.isArray(item.points)) continue
      const pts = item.points.map(parsePoint).filter((p): p is CoordinatePoint => p !== null)
      if (pts.length < 2) continue
      const tone =
        item.tone === "secondary" || item.tone === "tertiary" ? item.tone : "primary"
      curves.push({
        name: item.name.trim(),
        short_label: typeof item.short_label === "string" ? item.short_label.trim() : "",
        points: pts,
        style: item.style === "dashed" ? "dashed" : "solid",
        tone,
      })
    }
  }

  const shaded_regions: CoordinateShadedRegion[] = []
  if (Array.isArray(raw.shaded_regions)) {
    for (const item of raw.shaded_regions) {
      if (!isRecord(item) || !Array.isArray(item.polygon)) continue
      const polygon = item.polygon.map(parsePoint).filter((p): p is CoordinatePoint => p !== null)
      if (polygon.length < 3) continue
      const tone = item.tone === "warm" || item.tone === "muted" ? item.tone : "accent"
      shaded_regions.push({
        label: typeof item.label === "string" ? item.label.trim() : "",
        polygon,
        tone,
      })
    }
  }

  const annotations: CoordinateAnnotation[] = []
  if (Array.isArray(raw.annotations)) {
    for (const item of raw.annotations) {
      if (!isRecord(item) || typeof item.label !== "string") continue
      const x = asFinite(item.x)
      const y = asFinite(item.y)
      if (x === null || y === null || !item.label.trim()) continue
      annotations.push({
        x,
        y,
        label: item.label.trim(),
        marker: item.marker !== false,
      })
    }
  }

  if (raw.diagram_type === "flowchart" && (nodes.length < 2 || edges.length < 1)) {
    return null
  }
  if (raw.diagram_type === "coordinate" && curves.length < 1) {
    return null
  }

  return {
    kind: "diagram",
    diagram_type: raw.diagram_type,
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
    direction: raw.direction === "TD" ? "TD" : "LR",
    nodes,
    edges,
    x_label: typeof raw.x_label === "string" ? raw.x_label.trim() : "",
    y_label: typeof raw.y_label === "string" ? raw.y_label.trim() : "",
    x_min: asFinite(raw.x_min),
    x_max: asFinite(raw.x_max),
    y_min: asFinite(raw.y_min),
    y_max: asFinite(raw.y_max),
    curves,
    shaded_regions,
    annotations,
  }
}

function parseExtendedChartBlock(raw: Record<string, unknown>): ExtendedChartRichBlock | null {
  if (
    raw.chart_type !== "line" &&
    raw.chart_type !== "bar" &&
    raw.chart_type !== "stacked_bar"
  ) {
    return null
  }
  if (typeof raw.title !== "string" || !raw.title.trim()) return null
  if (
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3)
  ) {
    return null
  }
  if (!Array.isArray(raw.categories) || raw.categories.length < 2) return null
  const categories = raw.categories
    .filter((c): c is string => typeof c === "string" && c.trim().length > 0)
    .map((c) => c.trim())
  if (categories.length !== raw.categories.length) return null

  if (!Array.isArray(raw.series) || raw.series.length < 1) return null
  const series: ChartSeries[] = []
  for (const item of raw.series) {
    if (!isRecord(item) || typeof item.name !== "string" || !Array.isArray(item.values)) {
      return null
    }
    const vals = item.values.map(asFinite).filter((n): n is number => n !== null)
    if (vals.length !== categories.length) return null
    series.push({ name: item.name.trim(), values: vals })
  }

  const annotations: ChartAnnotation[] = []
  if (Array.isArray(raw.annotations)) {
    for (const item of raw.annotations) {
      if (!isRecord(item) || typeof item.label !== "string") continue
      const idx = asFinite(item.category_index)
      const val = asFinite(item.value)
      if (
        idx === null ||
        !Number.isInteger(idx) ||
        idx < 0 ||
        idx >= categories.length ||
        val === null ||
        !item.label.trim()
      ) {
        continue
      }
      annotations.push({ category_index: idx, value: val, label: item.label.trim() })
    }
  }

  return {
    kind: "chart",
    chart_type: raw.chart_type,
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    x_label: typeof raw.x_label === "string" ? raw.x_label.trim() : "",
    y_label: typeof raw.y_label === "string" ? raw.y_label.trim() : "",
    y_unit: typeof raw.y_unit === "string" ? raw.y_unit.trim() : "",
    categories,
    series,
    annotations,
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseMetricCardsBlock(raw: Record<string, unknown>): MetricCardsRichBlock | null {
  if (
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3)
  ) {
    return null
  }
  if (!Array.isArray(raw.cards) || raw.cards.length === 0) return null
  const cards: MetricCardItem[] = []
  for (const item of raw.cards) {
    if (!isRecord(item) || typeof item.label !== "string" || typeof item.value !== "string") {
      continue
    }
    const label = item.label.trim()
    const value = item.value.trim()
    if (!label || !value) continue
    const trend = item.trend === "up" || item.trend === "down" ? item.trend : "flat"
    cards.push({
      label,
      value,
      unit: typeof item.unit === "string" ? item.unit.trim() : "",
      delta: typeof item.delta === "string" ? item.delta.trim() : "",
      trend,
      note: typeof item.note === "string" ? item.note.trim() : "",
    })
  }
  if (cards.length === 0) return null
  return {
    kind: "metric_cards",
    title: typeof raw.title === "string" ? raw.title.trim() : "",
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    cards,
    linked_chart_title:
      typeof raw.linked_chart_title === "string" ? raw.linked_chart_title.trim() : "",
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseSourceImageBlock(raw: Record<string, unknown>): SourceImageRichBlock | null {
  if (typeof raw.citation_id !== "string" || !raw.citation_id.trim()) return null
  return {
    kind: "source_image",
    title: typeof raw.title === "string" ? raw.title.trim() : "",
    citation_id: raw.citation_id.trim(),
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseQuizBlockV3(raw: Record<string, unknown>): QuizRichBlock | null {
  if (
    typeof raw.title !== "string" ||
    !raw.title.trim() ||
    typeof raw.prompt !== "string" ||
    !raw.prompt.trim() ||
    typeof raw.explanation !== "string" ||
    !raw.explanation.trim() ||
    !Array.isArray(raw.options) ||
    raw.options.length < 2
  ) {
    return null
  }
  const options: QuizOption[] = []
  for (let i = 0; i < raw.options.length; i += 1) {
    const item = raw.options[i]
    if (!isRecord(item) || item.id !== QUIZ_OPTION_ORDER[i] || typeof item.text !== "string") {
      return null
    }
    options.push({ id: QUIZ_OPTION_ORDER[i], text: item.text.trim() })
  }
  if (
    typeof raw.correct_option_id !== "string" ||
    !options.some((o) => o.id === raw.correct_option_id)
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
    citation_ids: parseCitationIds(raw.citation_ids),
  }
}

function parseSupplyDemandBlockV3(raw: Record<string, unknown>): SupplyDemandRichBlock | null {
  if (
    typeof raw.title !== "string" ||
    !raw.title.trim() ||
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3) ||
    !isRecord(raw.params)
  ) {
    return null
  }
  const a = asFinite(raw.params.demand_intercept)
  const b = asFinite(raw.params.demand_slope)
  const c = asFinite(raw.params.supply_intercept)
  const d = asFinite(raw.params.supply_slope)
  if (a === null || b === null || c === null || d === null) return null
  return {
    kind: "supply_demand",
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    params: {
      demand_intercept: a,
      demand_slope: b,
      supply_intercept: c,
      supply_slope: d,
    },
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseInteractiveLabBlock(raw: Record<string, unknown>): InteractiveLabRichBlock | null {
  if (
    typeof raw.title !== "string" ||
    !raw.title.trim() ||
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3) ||
    !Array.isArray(raw.controls) ||
    !Array.isArray(raw.curves)
  ) {
    return null
  }
  const xMin = asFinite(raw.x_min)
  const xMax = asFinite(raw.x_max)
  const yMin = asFinite(raw.y_min)
  const yMax = asFinite(raw.y_max)
  if (xMin === null || xMax === null || yMin === null || yMax === null || xMax <= xMin || yMax <= yMin) {
    return null
  }
  const controls: InteractiveControl[] = []
  for (const item of raw.controls) {
    if (!isRecord(item) || typeof item.id !== "string" || typeof item.label !== "string") continue
    const minV = asFinite(item.min_value)
    const maxV = asFinite(item.max_value)
    const stepV = asFinite(item.step)
    const defV = asFinite(item.default_value)
    if (minV === null || maxV === null || stepV === null || defV === null) continue
    const cType =
      item.control_type === "number" || item.control_type === "toggle"
        ? item.control_type
        : "slider"
    controls.push({
      id: item.id.trim(),
      label: item.label.trim(),
      control_type: cType,
      min_value: minV,
      max_value: maxV,
      step: stepV,
      default_value: defV,
      unit: typeof item.unit === "string" ? item.unit.trim() : "",
    })
  }
  const curves: InteractiveCurve[] = []
  for (const item of raw.curves) {
    if (!isRecord(item) || typeof item.name !== "string" || typeof item.expr !== "string") continue
    if (!item.name.trim() || !item.expr.trim()) continue
    const tone =
      item.tone === "secondary" || item.tone === "tertiary" ? item.tone : "primary"
    curves.push({
      name: item.name.trim(),
      short_label: typeof item.short_label === "string" ? item.short_label.trim() : "",
      expr: item.expr.trim(),
      x_from_expr: typeof item.x_from_expr === "string" ? item.x_from_expr.trim() : "",
      x_to_expr: typeof item.x_to_expr === "string" ? item.x_to_expr.trim() : "",
      style: item.style === "dashed" ? "dashed" : "solid",
      tone,
    })
  }
  if (controls.length === 0 || curves.length === 0) return null

  const shaded_regions: InteractiveShadedRegion[] = []
  if (Array.isArray(raw.shaded_regions)) {
    for (const item of raw.shaded_regions) {
      if (
        !isRecord(item) ||
        typeof item.top_expr !== "string" ||
        typeof item.bottom_expr !== "string" ||
        typeof item.x_from_expr !== "string" ||
        typeof item.x_to_expr !== "string"
      ) {
        continue
      }
      const tone = item.tone === "warm" || item.tone === "muted" ? item.tone : "accent"
      shaded_regions.push({
        label: typeof item.label === "string" ? item.label.trim() : "",
        top_expr: item.top_expr.trim(),
        bottom_expr: item.bottom_expr.trim(),
        x_from_expr: item.x_from_expr.trim(),
        x_to_expr: item.x_to_expr.trim(),
        tone,
      })
    }
  }

  const key_points: InteractivePoint[] = []
  if (Array.isArray(raw.key_points)) {
    for (const item of raw.key_points) {
      if (
        !isRecord(item) ||
        typeof item.label !== "string" ||
        typeof item.x_expr !== "string" ||
        typeof item.y_expr !== "string"
      ) {
        continue
      }
      if (!item.label.trim() || !item.x_expr.trim() || !item.y_expr.trim()) continue
      key_points.push({
        label: item.label.trim(),
        x_expr: item.x_expr.trim(),
        y_expr: item.y_expr.trim(),
        marker: item.marker !== false,
      })
    }
  }

  const derived_metrics: InteractiveMetric[] = []
  if (Array.isArray(raw.derived_metrics)) {
    for (const item of raw.derived_metrics) {
      if (!isRecord(item) || typeof item.label !== "string" || typeof item.expr !== "string") continue
      if (!item.label.trim() || !item.expr.trim()) continue
      const prec = asFinite(item.precision)
      derived_metrics.push({
        label: item.label.trim(),
        expr: item.expr.trim(),
        unit: typeof item.unit === "string" ? item.unit.trim() : "",
        precision: prec !== null ? Math.max(0, Math.min(4, Math.trunc(prec))) : 2,
        note: typeof item.note === "string" ? item.note.trim() : "",
      })
    }
  }

  return {
    kind: "interactive_lab",
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    summary_formula: typeof raw.summary_formula === "string" ? raw.summary_formula.trim() : "",
    x_label: typeof raw.x_label === "string" ? raw.x_label.trim() : "",
    y_label: typeof raw.y_label === "string" ? raw.y_label.trim() : "",
    x_min: xMin,
    x_max: xMax,
    y_min: yMin,
    y_max: yMax,
    controls,
    curves,
    shaded_regions,
    key_points,
    derived_metrics,
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseDataTableBlock(raw: Record<string, unknown>): DataTableRichBlock | null {
  if (
    typeof raw.title !== "string" ||
    !raw.title.trim() ||
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3) ||
    !Array.isArray(raw.columns) ||
    raw.columns.length < 2 ||
    !Array.isArray(raw.rows) ||
    raw.rows.length < 1
  ) {
    return null
  }
  const columns: DataTableColumn[] = []
  for (const item of raw.columns) {
    if (!isRecord(item) || typeof item.label !== "string" || !item.label.trim()) return null
    const align =
      item.align === "right" || item.align === "center" ? item.align : "left"
    columns.push({
      label: item.label.trim(),
      unit: typeof item.unit === "string" ? item.unit.trim() : "",
      align,
      numeric: Boolean(item.numeric),
    })
  }
  const rows: string[][] = []
  for (const row of raw.rows) {
    if (!Array.isArray(row) || row.length !== columns.length) return null
    if (!row.every((c) => typeof c === "string")) return null
    rows.push(row.map((c) => c.trim()))
  }
  const sortCol = asFinite(raw.default_sort_col)
  return {
    kind: "data_table",
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    columns,
    rows,
    default_sort_col:
      sortCol !== null && Number.isInteger(sortCol) && sortCol >= 0 && sortCol < columns.length
        ? sortCol
        : null,
    default_sort_dir: raw.default_sort_dir === "desc" ? "desc" : "asc",
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseGlossaryBlock(raw: Record<string, unknown>): GlossaryRichBlock | null {
  if (
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3) ||
    !Array.isArray(raw.terms) ||
    raw.terms.length === 0
  ) {
    return null
  }
  const terms: GlossaryTerm[] = []
  for (const item of raw.terms) {
    if (
      !isRecord(item) ||
      typeof item.term !== "string" ||
      !item.term.trim() ||
      typeof item.short_def !== "string" ||
      !item.short_def.trim()
    ) {
      continue
    }
    terms.push({
      term: item.term.trim(),
      short_def: item.short_def.trim(),
      detail: typeof item.detail === "string" ? item.detail.trim() : "",
      formula: typeof item.formula === "string" ? item.formula.trim() : "",
      citation_ids: parseCitationIds(item.citation_ids),
    })
  }
  if (terms.length === 0) return null
  return {
    kind: "glossary",
    title: typeof raw.title === "string" && raw.title.trim() ? raw.title.trim() : "核心术语速释",
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    terms,
  }
}

function parseFlashcardsBlock(raw: Record<string, unknown>): FlashcardsRichBlock | null {
  if (
    typeof raw.title !== "string" ||
    !raw.title.trim() ||
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3) ||
    !Array.isArray(raw.cards) ||
    raw.cards.length < 2
  ) {
    return null
  }
  const cards: FlashcardItem[] = []
  for (const item of raw.cards) {
    if (
      !isRecord(item) ||
      typeof item.front !== "string" ||
      !item.front.trim() ||
      typeof item.back !== "string" ||
      !item.back.trim()
    ) {
      continue
    }
    cards.push({
      front: item.front.trim(),
      back: item.back.trim(),
      hint: typeof item.hint === "string" ? item.hint.trim() : "",
      tag: typeof item.tag === "string" ? item.tag.trim() : "",
      citation_ids: parseCitationIds(item.citation_ids),
    })
  }
  if (cards.length < 2) return null
  return {
    kind: "flashcards",
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    cards,
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseQuizSetBlock(raw: Record<string, unknown>): QuizSetRichBlock | null {
  if (
    typeof raw.title !== "string" ||
    !raw.title.trim() ||
    typeof raw.data_origin !== "string" ||
    !VALID_DATA_ORIGINS.has(raw.data_origin as DataOriginV3) ||
    !Array.isArray(raw.questions) ||
    raw.questions.length === 0
  ) {
    return null
  }
  const questions: QuizSetQuestion[] = []
  for (const item of raw.questions) {
    if (
      !isRecord(item) ||
      typeof item.id !== "string" ||
      !item.id.trim() ||
      typeof item.prompt !== "string" ||
      !item.prompt.trim() ||
      typeof item.explanation !== "string" ||
      !item.explanation.trim()
    ) {
      continue
    }
    const qType =
      item.question_type === "true_false" || item.question_type === "numeric"
        ? item.question_type
        : "single_choice"
    if (qType === "numeric") {
      const numAns = asFinite(item.numeric_answer)
      if (numAns === null) continue
      const tol = asFinite(item.numeric_tolerance)
      questions.push({
        id: item.id.trim(),
        question_type: "numeric",
        prompt: item.prompt.trim(),
        options: [],
        correct_option_id: null,
        numeric_answer: numAns,
        numeric_tolerance: tol !== null && tol >= 0 ? tol : 0.01,
        numeric_unit: typeof item.numeric_unit === "string" ? item.numeric_unit.trim() : "",
        explanation: item.explanation.trim(),
        knowledge_tag: typeof item.knowledge_tag === "string" ? item.knowledge_tag.trim() : "",
        citation_ids: parseCitationIds(item.citation_ids),
      })
      continue
    }
    if (!Array.isArray(item.options) || item.options.length < 2) continue
    const options: QuizOption[] = []
    let validOpts = true
    for (let i = 0; i < item.options.length; i += 1) {
      const opt = item.options[i]
      if (!isRecord(opt) || opt.id !== QUIZ_OPTION_ORDER[i] || typeof opt.text !== "string") {
        validOpts = false
        break
      }
      options.push({ id: QUIZ_OPTION_ORDER[i], text: opt.text.trim() })
    }
    if (
      !validOpts ||
      typeof item.correct_option_id !== "string" ||
      !options.some((o) => o.id === item.correct_option_id)
    ) {
      continue
    }
    questions.push({
      id: item.id.trim(),
      question_type: qType,
      prompt: item.prompt.trim(),
      options,
      correct_option_id: item.correct_option_id as QuizOptionId,
      numeric_answer: null,
      numeric_tolerance: 0,
      numeric_unit: "",
      explanation: item.explanation.trim(),
      knowledge_tag: typeof item.knowledge_tag === "string" ? item.knowledge_tag.trim() : "",
      citation_ids: parseCitationIds(item.citation_ids),
    })
  }
  if (questions.length === 0 || new Set(questions.map(({ id }) => id)).size !== questions.length) return null
  return {
    kind: "quiz_set",
    title: raw.title.trim(),
    data_origin: raw.data_origin as DataOriginV3,
    citation_ids: parseCitationIds(raw.citation_ids),
    questions,
    caption: typeof raw.caption === "string" ? raw.caption.trim() : "",
  }
}

function parseSingleBlockV3(raw: unknown): AnswerBlockV3 {
  if (!isRecord(raw)) {
    return {
      kind: "degraded",
      originalKind: "unknown",
      reason: "该内容块结构异常，已独立降级显示。",
    }
  }
  const kind = typeof raw.kind === "string" ? raw.kind : "unknown"
  let parsed: AnswerBlockV3 | null = null
  if (kind === "markdown") parsed = parseMarkdownBlock(raw)
  else if (kind === "diagram") parsed = parseDiagramBlock(raw)
  else if (kind === "chart") parsed = parseExtendedChartBlock(raw)
  else if (kind === "metric_cards") parsed = parseMetricCardsBlock(raw)
  else if (kind === "source_image") parsed = parseSourceImageBlock(raw)
  else if (kind === "quiz") parsed = parseQuizBlockV3(raw)
  else if (kind === "supply_demand") parsed = parseSupplyDemandBlockV3(raw)
  else if (kind === "interactive_lab") parsed = parseInteractiveLabBlock(raw)
  else if (kind === "data_table") parsed = parseDataTableBlock(raw)
  else if (kind === "glossary") parsed = parseGlossaryBlock(raw)
  else if (kind === "flashcards") parsed = parseFlashcardsBlock(raw)
  else if (kind === "quiz_set") parsed = parseQuizSetBlock(raw)

  if (parsed !== null) return parsed
  return {
    kind: "degraded",
    originalKind: kind,
    reason: `组件「${kind}」参数无效或不受支持，已局部降级，不影响其余内容。`,
  }
}

export function isAnswerContentV3Shape(raw: unknown): raw is Record<string, unknown> {
  if (!isRecord(raw)) return false
  if (raw.schema_version !== 3) return false
  if (
    typeof raw.mode !== "string" ||
    !VALID_MODES.has(raw.mode as TurnMode) ||
    typeof raw.provider !== "string" ||
    !VALID_PROVIDERS.has(raw.provider as ProviderName)
  ) {
    return false
  }
  return Array.isArray(raw.blocks) && raw.blocks.length > 0 && Array.isArray(raw.citations)
}

export function parseAnswerContentV3(
  raw: Record<string, unknown>,
  citations: CitationSnapshot[],
): AnswerContentV3 | null {
  if (!isAnswerContentV3Shape(raw)) return null
  const blocks = (raw.blocks as unknown[]).map(parseSingleBlockV3)
  let usage: AnswerUsage | null = null
  if (isRecord(raw.usage)) {
    usage = {
      input_tokens: asFinite(raw.usage.input_tokens),
      output_tokens: asFinite(raw.usage.output_tokens),
    }
  }
  const retrievalMode =
    raw.retrieval_mode === "direct_read" ||
    raw.retrieval_mode === "hybrid" ||
    raw.retrieval_mode === "pageindex" ||
    raw.retrieval_mode === "lexical"
      ? raw.retrieval_mode
      : null
  const suggestedFollowup =
    typeof raw.suggested_followup === "string" && raw.suggested_followup.trim().length > 0
      ? raw.suggested_followup.trim()
      : null
  return {
    schema_version: 3,
    mode: raw.mode as TurnMode,
    provider: raw.provider as ProviderName,
    model: typeof raw.model === "string" ? raw.model : null,
    reasoning_effort: typeof raw.reasoning_effort === "string" ? raw.reasoning_effort : null,
    usage,
    ...(retrievalMode ? { retrieval_mode: retrievalMode } : {}),
    blocks,
    citations,
    ...(suggestedFollowup ? { suggested_followup: suggestedFollowup } : {}),
  }
}
