import type { Parameters as SupplyDemandParams } from "../../../market"

export type LearningAidKind =
  | "diagram"
  | "chart"
  | "supply_demand"
  | "quiz"
  | "interactive"
  | "flashcards"
  | "scaffold_card"
export type LearningAidMode = "disabled" | "manual" | "auto"
export type LearningDataOrigin = "course" | "example"
export type QuizOptionId = "A" | "B" | "C" | "D"

export interface LearningAidPreferences {
  diagram?: LearningAidMode
  chart: LearningAidMode
  supply_demand: LearningAidMode
  quiz: LearningAidMode
  interactive?: LearningAidMode
  flashcards?: LearningAidMode
  scaffold_card?: LearningAidMode
}

export interface LearningAidRequest {
  requested: LearningAidKind[]
  auto: LearningAidKind[]
}

export interface ChartSeries {
  name: string
  values: number[]
}

export interface ChartLearningBlock {
  kind: "chart"
  chart_type: "line" | "bar"
  title: string
  data_origin: LearningDataOrigin
  citation_ids: string[]
  x_label: string
  y_label: string
  y_unit: string
  categories: string[]
  series: ChartSeries[]
  caption: string
}

export interface SupplyDemandLearningBlock {
  kind: "supply_demand"
  title: string
  data_origin: LearningDataOrigin
  citation_ids: string[]
  params: SupplyDemandParams
  caption: string
}

export interface QuizOption {
  id: QuizOptionId
  text: string
}

export interface QuizLearningBlock {
  kind: "quiz"
  title: string
  prompt: string
  options: QuizOption[]
  correct_option_id: QuizOptionId
  explanation: string
  citation_ids: string[]
}

export type LearningBlock =
  | ChartLearningBlock
  | SupplyDemandLearningBlock
  | QuizLearningBlock
