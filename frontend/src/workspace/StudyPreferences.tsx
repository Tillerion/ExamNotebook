import { createContext, useEffect, useState } from "react"
import { READING_PAPERS, type ReadingPaper, type ThemeMode, type WorkspacePreferences } from "./preferences"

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
    {(["readingSize", "readingSpacing"] as const).map(key => {
      const size = key === "readingSize"
      const label = size ? "内容字号" : "正文行距"
      return <label key={key} className="sn-appearance-row sn-study-slider">
        <span className="sn-appearance-label">{label}</span>
        <input type="range" aria-label={label} min={size ? 15 : 1.5} max={size ? 23 : 2.2} step={size ? .1 : .01}
          value={prefs[key]} onChange={event => update({ [key]: event.currentTarget.valueAsNumber })} />
        <output>{prefs[key].toFixed(size ? 1 : 2)}{size ? " px" : " 倍"}</output>
      </label>
    })}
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
