import { storageKey, storage as scopedStorage } from "../../../cloud/client"
import type {
  LearningAidKind,
  LearningAidMode,
  LearningAidPreferences,
  LearningAidRequest,
} from "./types"

export const LEARNING_AID_PREFS_STORAGE_KEY =
  "examnotebook.learning-aids.prefs.v1"

export const LEARNING_AID_KINDS: readonly LearningAidKind[] = [
  "chart",
  "quiz",
]

export const LEARNING_AID_MODES: readonly {
  id: LearningAidMode
  label: string
}[] = [
  { id: "disabled", label: "关闭" },
  { id: "manual", label: "手动" },
  { id: "auto", label: "自动" },
]

export const LEARNING_AID_META: Record<
  LearningAidKind,
  { label: string; shortLabel: string }
> = {
  diagram: { label: "结构 / 流程图", shortLabel: "结构图" },
  chart: { label: "SVG 图表", shortLabel: "图表" },
  supply_demand: { label: "供需演示", shortLabel: "供需" },
  quiz: { label: "随堂小测", shortLabel: "小测" },
  interactive: { label: "动态模拟", shortLabel: "动态模拟" },
  flashcards: { label: "知识闪卡", shortLabel: "闪卡" },
  scaffold_card: { label: "分步 / 避坑卡", shortLabel: "分步避坑" },
}

export const DEFAULT_LEARNING_AID_PREFERENCES: LearningAidPreferences = {
  chart: "manual",
  supply_demand: "disabled",
  quiz: "manual",
}

const listeners = new Set<() => void>()

function isLearningAidMode(value: unknown): value is LearningAidMode {
  return value === "disabled" || value === "manual" || value === "auto"
}

export function sanitizeLearningAidPreferences(
  raw: unknown,
): LearningAidPreferences {
  if (!raw || typeof raw !== "object") {
    return { ...DEFAULT_LEARNING_AID_PREFERENCES }
  }
  const obj = raw as Record<string, unknown>
  return {
    chart: isLearningAidMode(obj.chart)
      ? obj.chart
      : DEFAULT_LEARNING_AID_PREFERENCES.chart,
    supply_demand: "disabled",
    quiz: isLearningAidMode(obj.quiz)
      ? obj.quiz
      : DEFAULT_LEARNING_AID_PREFERENCES.quiz,
  }
}

export function areLearningAidPreferencesEqual(
  a: LearningAidPreferences,
  b: LearningAidPreferences,
): boolean {
  return (
    a.chart === b.chart &&
    a.supply_demand === b.supply_demand &&
    a.quiz === b.quiz
  )
}

export function loadLearningAidPreferences(
  storage?: Pick<Storage, "getItem"> | null,
): LearningAidPreferences {
  try {
    const store =
      storage !== undefined
        ? storage
        : typeof window !== "undefined"
          ? scopedStorage("localStorage")
          : null
    if (!store) return { ...DEFAULT_LEARNING_AID_PREFERENCES }
    const raw = store.getItem(LEARNING_AID_PREFS_STORAGE_KEY)
    if (!raw) return { ...DEFAULT_LEARNING_AID_PREFERENCES }
    return sanitizeLearningAidPreferences(JSON.parse(raw))
  } catch {
    return { ...DEFAULT_LEARNING_AID_PREFERENCES }
  }
}

export function saveLearningAidPreferences(
  prefs: LearningAidPreferences,
  storage?: Pick<Storage, "setItem"> | null,
): LearningAidPreferences {
  const sanitized = sanitizeLearningAidPreferences(prefs)
  try {
    const store =
      storage !== undefined
        ? storage
        : typeof window !== "undefined"
          ? scopedStorage("localStorage")
          : null
    if (store) {
      store.setItem(LEARNING_AID_PREFS_STORAGE_KEY, JSON.stringify(sanitized))
    }
  } catch {
    // Ignore storage quota or security restrictions cleanly.
  }
  if (storage === undefined) {
    for (const listener of listeners) {
      listener()
    }
  }
  return sanitized
}

export function subscribeLearningAidPreferences(
  listener: () => void,
): () => void {
  listeners.add(listener)
  const onStorage = (event: StorageEvent) => {
    if (event.key === storageKey(LEARNING_AID_PREFS_STORAGE_KEY)) {
      listener()
    }
  }
  if (typeof window !== "undefined") {
    window.addEventListener("storage", onStorage)
  }
  return () => {
    listeners.delete(listener)
    if (typeof window !== "undefined") {
      window.removeEventListener("storage", onStorage)
    }
  }
}

export function buildTurnLearningAidRequest(
  effectiveModes: LearningAidPreferences,
  manualTriggers: ReadonlySet<LearningAidKind>,
): LearningAidRequest | undefined {
  const requested: LearningAidKind[] = []
  const auto: LearningAidKind[] = []

  for (const kind of LEARNING_AID_KINDS) {
    const mode = effectiveModes[kind]
    if (mode === "manual") {
      if (manualTriggers.has(kind)) {
        requested.push(kind)
      }
    } else if (mode === "auto") {
      auto.push(kind)
    }
  }

  if (requested.length === 0 && auto.length === 0) {
    return undefined
  }
  return { requested, auto }
}
