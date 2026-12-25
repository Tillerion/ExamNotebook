import { createContext, useEffect, useState } from "react"
import {
  MAX_READING_SIZE,
  MAX_READING_SPACING,
  MIN_READING_SIZE,
  MIN_READING_SPACING,
  READING_PAPERS,
  READING_SIZE_DECIMALS,
  READING_SIZE_FINE_STEP,
  READING_SIZE_LARGE_STEP,
  READING_SIZE_STEP,
  READING_SPACING_DECIMALS,
  READING_SPACING_FINE_STEP,
  READING_SPACING_LARGE_STEP,
  READING_SPACING_STEP,
  STUDY_DEFAULTS,
  type ReadingPaper,
  type ThemeMode,
  type WorkspacePreferences,
} from "./preferences"
import { TypographyRangeControl } from "./TypographyRangeControl"

export const ReadingActions = createContext<{
  home: () => void
  settings: () => void
  toggleFocus?: () => void
  focused: boolean
} | null>(null)

export const GradingContext = createContext({ instant: true, setInstant: (_instant: boolean) => {} })

export function useResolvedTheme(mode: ThemeMode) {
  const [dark, setDark] = useState(() => window.matchMedia("(prefers-color-scheme: dark)").matches)
  useEffect(() => {
    const query = window.matchMedia("(prefers-color-scheme: dark)")
    const sync = () => setDark(query.matches)
    sync()
    query.addEventListener("change", sync)
    return () => query.removeEventListener("change", sync)
  }, [])
  return mode === "system" ? (dark ? "dark" : "light") : mode
}

export function StudyPreferences({ prefs, update }: {
  prefs: WorkspacePreferences
  update: (patch: Partial<WorkspacePreferences>) => void
}) {
  return <>
    <div className="sn-study-preview sn-study-text">
      <strong>供需均衡</strong>
      <div>当 Q<sub>d</sub> = Q<sub>s</sub> 时，市场达到均衡（Equilibrium）。</div>
    </div>
    <div className="sn-appearance-row">
      <span className="sn-appearance-label">阅读背景</span>
      <div className="sn-segmented sn-appearance-options" role="group" aria-label="阅读背景">
        {(Object.keys(READING_PAPERS) as ReadingPaper[]).map(key => (
          <button type="button" key={key} aria-pressed={prefs.readingPaper === key}
            className={`sn-segmented-btn${prefs.readingPaper === key ? " is-active" : ""}`}
            onClick={() => update({ readingPaper: key })}><span>{READING_PAPERS[key][0]}</span><span aria-hidden>{prefs.readingPaper===key?"✓":""}</span></button>
        ))}
      </div>
    </div>
    <TypographyRangeControl
      label="内容字号"
      value={prefs.readingSize}
      defaultValue={STUDY_DEFAULTS.readingSize}
      min={MIN_READING_SIZE}
      max={MAX_READING_SIZE}
      sliderStep={READING_SIZE_FINE_STEP}
      keyboardStep={READING_SIZE_STEP}
      largeStep={READING_SIZE_LARGE_STEP}
      decimals={READING_SIZE_DECIMALS}
      unit="px"
      testIdPrefix="reading-size"
      onChange={readingSize => update({ readingSize })}
    />
    <TypographyRangeControl
      label="正文行距"
      value={prefs.readingSpacing}
      defaultValue={STUDY_DEFAULTS.readingSpacing}
      min={MIN_READING_SPACING}
      max={MAX_READING_SPACING}
      sliderStep={READING_SPACING_FINE_STEP}
      keyboardStep={READING_SPACING_STEP}
      largeStep={READING_SPACING_LARGE_STEP}
      decimals={READING_SPACING_DECIMALS}
      unit="倍"
      testIdPrefix="reading-spacing"
      onChange={readingSpacing => update({ readingSpacing })}
    />
    <div className="sn-appearance-row">
      <span className="sn-appearance-label">单选与判断题</span>
      <div className="sn-segmented" role="group" aria-label="随堂判题">
        {[true, false].map(instant => <button type="button" key={String(instant)}
          aria-pressed={prefs.instantGrade === instant}
          className={`sn-segmented-btn${prefs.instantGrade === instant ? " is-active" : ""}`}
          onClick={() => update({ instantGrade: instant })}><span>{instant ? "点选即判" : "确认后判题"}</span><span aria-hidden>{prefs.instantGrade===instant?"✓":""}</span></button>)}
      </div>
    </div>
  </>
}
