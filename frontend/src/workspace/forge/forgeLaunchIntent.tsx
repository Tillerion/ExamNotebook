import { Compass, RotateCcw, X } from "lucide-react"

export type ForgeLaunchTarget =
  | "quiz"
  | "exam-paper"
  | "flashcards"
  | "report"
  | "mindmap"
  | "interactive-html"
  | "mistakes"

export interface ForgeQuizCountPreset {
  single_choice: number
  multiple_choice: number
  true_false: number
  fill_blank: number
}

export interface ForgeLaunchIntent {
  nonce: number
  notebookId: string
  target: ForgeLaunchTarget
  topic: string
  chapterLabel?: string
  extraPrompt: string
  focusWeakPoints: boolean
  actionMode: "create" | "filter"
  fromLabel?: string
  /** Optional target total question count for targeted quiz launches (e.g. "5 题定向测验"). */
  quizTotalCount?: number
  /** Optional explicit per-type question counts for targeted quiz launches. */
  quizCounts?: Partial<ForgeQuizCountPreset>
}

const QUIZ_COUNT_KEYS: readonly (keyof ForgeQuizCountPreset)[] = [
  "single_choice",
  "multiple_choice",
  "true_false",
  "fill_blank",
]

/**
 * Proportionally scale a user's default quiz type distribution to an exact target total
 * (Hamilton / largest-remainder method), preserving preferred zero/non-zero question types.
 */
export function resolveIntentQuizCounts(
  baseCounts: ForgeQuizCountPreset,
  intent: Pick<ForgeLaunchIntent, "quizTotalCount" | "quizCounts"> | null | undefined,
): ForgeQuizCountPreset | null {
  if (!intent) return null
  if (intent.quizCounts) {
    const explicit: ForgeQuizCountPreset = {
      single_choice: Math.max(0, Math.round(intent.quizCounts.single_choice ?? 0)),
      multiple_choice: Math.max(0, Math.round(intent.quizCounts.multiple_choice ?? 0)),
      true_false: Math.max(0, Math.round(intent.quizCounts.true_false ?? 0)),
      fill_blank: Math.max(0, Math.round(intent.quizCounts.fill_blank ?? 0)),
    }
    const explicitSum =
      explicit.single_choice + explicit.multiple_choice + explicit.true_false + explicit.fill_blank
    if (explicitSum > 0) return explicit
  }
  const rawTotal = intent.quizTotalCount
  if (typeof rawTotal !== "number" || !Number.isFinite(rawTotal) || rawTotal <= 0) {
    return null
  }
  const targetTotal = Math.max(1, Math.min(100, Math.round(rawTotal)))
  const baseTotal = QUIZ_COUNT_KEYS.reduce((sum, key) => sum + Math.max(0, baseCounts[key] || 0), 0)
  if (baseTotal <= 0) {
    return { single_choice: targetTotal, multiple_choice: 0, true_false: 0, fill_blank: 0 }
  }
  const result: ForgeQuizCountPreset = {
    single_choice: 0,
    multiple_choice: 0,
    true_false: 0,
    fill_blank: 0,
  }
  const remainders: Array<{ key: keyof ForgeQuizCountPreset; rem: number; base: number }> = []
  let assigned = 0
  for (const key of QUIZ_COUNT_KEYS) {
    const base = Math.max(0, baseCounts[key] || 0)
    if (base === 0) continue
    const exact = (base * targetTotal) / baseTotal
    const floorVal = Math.floor(exact)
    result[key] = floorVal
    assigned += floorVal
    remainders.push({ key, rem: exact - floorVal, base })
  }
  remainders.sort((a, b) => b.rem - a.rem || b.base - a.base)
  let remaining = targetTotal - assigned
  let idx = 0
  while (remaining > 0 && remainders.length > 0) {
    result[remainders[idx % remainders.length].key] += 1
    remaining -= 1
    idx += 1
  }
  return result
}

export interface ForgeStudyToolEntry {
  target: ForgeLaunchTarget
  label: string
  shortHint: string
  actionMode: "create" | "filter"
  buildPrompt: (topic: string, customNote: string, chapterLabel?: string) => string
}

/**
 * Unified extensible registry of Forge tools available inside the compact "去研习" launcher.
 * Future V2-6 modules (Interactive HTML, Interactive Study Book, Slides, etc.) simply append one entry here.
 */
export const FORGE_STUDY_TOOLS: readonly ForgeStudyToolEntry[] = [
  {
    target: "quiz",
    label: "交互测验",
    shortHint: "定向刷题与薄弱辨析",
    actionMode: "create",
    buildPrompt: (topic, note, chapter) =>
      [
        `请围绕考点「${topic}」${chapter ? `（${chapter}）` : ""}集中出题，重点检验核心理解与易错边界。`,
        note.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
  },
  {
    target: "exam-paper",
    label: "专题模拟卷",
    shortHint: "按考点/本章出专题卷",
    actionMode: "create",
    buildPrompt: (topic, note, chapter) =>
      [
        `请围绕「${topic}」${chapter ? `（所属章节：${chapter}）` : ""}命制专题模拟试卷，覆盖核心概念、推导与应用大题。`,
        note.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
  },
  {
    target: "flashcards",
    label: "FSRS 闪卡",
    shortHint: "筛选复习或定向制卡",
    actionMode: "create",
    buildPrompt: (topic, note, chapter) =>
      [
        `请围绕考点「${topic}」${chapter ? `（${chapter}）` : ""}提炼核心定义、关键公式与易混对比，制作高质量记忆与挖空闪卡。`,
        note.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
  },
  {
    target: "report",
    label: "精选精讲报告",
    shortHint: "生成深度结构化讲义",
    actionMode: "create",
    buildPrompt: (topic, note, chapter) =>
      [
        `请围绕「${topic}」${chapter ? `（${chapter}）` : ""}编写一份逻辑清晰、包含适用条件、典型例题与易错总结的深度精讲报告。`,
        note.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
  },
  {
    target: "mindmap",
    label: "专题思维导图",
    shortHint: "展开本考点知识脉络",
    actionMode: "create",
    buildPrompt: (topic, note, chapter) =>
      [
        `请围绕「${topic}」${chapter ? `（${chapter}）` : ""}构建层级清晰的专题知识思维导图，突出前置概念、核心结论与常见易混点。`,
        note.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
  },
  {
    target: "interactive-html",
    label: "交互式学习网页",
    shortHint: "动态模拟 / 滑块演示 / 自检",
    actionMode: "create",
    buildPrompt: (topic, note, chapter) =>
      [
        `请围绕「${topic}」${chapter ? `（${chapter}）` : ""}制作一个可交互的离线学习网页，包含直观动态演示或参数调节、核心公式与随堂检验。`,
        note.trim(),
      ]
        .filter(Boolean)
        .join("\n"),
  },
  {
    target: "mistakes",
    label: "筛看本考点错题",
    shortHint: "直达错题本专刷此项",
    actionMode: "filter",
    buildPrompt: (topic) => topic,
  },
]

export interface ForgeHandoffBannerProps {
  intent: ForgeLaunchIntent | null
  target: ForgeLaunchTarget
  description?: string
  onClear?: () => void
  onBackToPath?: () => void
}

export function ForgeHandoffBanner({
  intent,
  target,
  description,
  onClear,
  onBackToPath,
}: ForgeHandoffBannerProps) {
  if (!intent || intent.target !== target) return null
  return (
    <div
      className="sn-forge-handoff-banner"
      role="status"
      data-testid={`forge-handoff-banner-${target}`}
    >
      <div className="sn-forge-handoff-main">
        <Compass size={15} aria-hidden="true" />
        <span>
          <strong>{intent.fromLabel || "来自学情路径"}：「{intent.topic}」</strong>
          {intent.chapterLabel ? ` · ${intent.chapterLabel}` : ""}
          {description ? ` — ${description}` : ""}
        </span>
      </div>
      <div className="sn-forge-handoff-ops">
        {onBackToPath && (
          <button
            type="button"
            className="sn-forge-handoff-btn"
            onClick={onBackToPath}
          >
            <RotateCcw size={12} aria-hidden="true" />
            <span>返回路径</span>
          </button>
        )}
        {onClear && (
          <button
            type="button"
            className="sn-forge-handoff-btn"
            onClick={onClear}
          >
            <X size={12} aria-hidden="true" />
            <span>清除预填</span>
          </button>
        )}
      </div>
    </div>
  )
}
