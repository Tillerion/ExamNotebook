import { createContext, useEffect, useMemo, useState, type CSSProperties } from "react"
import {
  FONT_PRESETS,
  HARMONYOS_DOWNLOAD_URL,
  READING_LATIN_FONTS,
  READING_ZH_FONTS,
  UI_LATIN_FONTS,
  UI_ZH_FONTS,
  detectHarmonyOsSansAvailable,
  getFontPreferenceCssVars,
  getReadingLatinFontOption,
  getReadingZhFontOption,
  getUiLatinFontOption,
  getUiZhFontOption,
  matchFontPreset,
  type ReadingLatinFontId,
  type ReadingZhFontId,
  type UiLatinFontId,
  type UiZhFontId,
} from "./fonts/fontCatalog"
import { SafePlainMathContent } from "./markdown"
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

export function StudyPreferences({ prefs, update, harmonyOsAvailable }: {
  prefs: WorkspacePreferences
  update: (patch: Partial<WorkspacePreferences>) => void
  harmonyOsAvailable?: boolean
}) {
  const activePreset = matchFontPreset(prefs)
  const detectedHarmonyOs = useMemo(
    () => (harmonyOsAvailable !== undefined ? harmonyOsAvailable : detectHarmonyOsSansAvailable()),
    [harmonyOsAvailable],
  )
  const needsHarmonyNotice =
    !detectedHarmonyOs &&
    (prefs.readingZhFont === "harmonyos-sans" || prefs.uiZhFont === "harmonyos-sans")

  const readingZhOpt = getReadingZhFontOption(prefs.readingZhFont)
  const readingLatinOpt = getReadingLatinFontOption(prefs.readingLatinFont)
  const uiZhOpt = getUiZhFontOption(prefs.uiZhFont)
  const uiLatinOpt = getUiLatinFontOption(prefs.uiLatinFont)

  const previewStyle = useMemo(
    () => getFontPreferenceCssVars(prefs) as CSSProperties,
    [prefs.readingZhFont, prefs.readingLatinFont, prefs.uiZhFont, prefs.uiLatinFont],
  )

  return <>
    <div
      className="sn-study-preview sn-study-text"
      style={previewStyle}
      data-testid="font-live-preview"
    >
      <div className="sn-study-preview-meta" data-testid="font-preview-meta">
        <span>阅读：{readingZhOpt.label} + {readingLatinOpt.label}</span>
        <span aria-hidden>·</span>
        <span>界面：{uiZhOpt.label} + {uiLatinOpt.label}</span>
      </div>
      <div className="sn-study-preview-h1" data-testid="font-preview-heading">
        供需均衡与比较静态分析（700 粗体标题）
      </div>
      <div className="sn-study-preview-h2" data-testid="font-preview-subheading">
        2.1 均衡价格与弹性测算（600 副标题）
      </div>
      <div className="sn-study-preview-body" data-testid="font-preview-body">
        <SafePlainMathContent
          content="当需求函数 $Q_d(P) = 100 - 2P$ 与供给函数 $Q_s(P) = 20 + 2P$ 相等时，市场在 $P^* = 20$、$Q^* = 60$ 处达到均衡（Equilibrium · 2026 年例题）。"
        />
      </div>
    </div>

    <div className="sn-appearance-row sn-appearance-row-stack">
      <div className="sn-appearance-row-head">
        <span className="sn-appearance-label">快速风格预设</span>
        <span className="sn-appearance-hint" data-testid="font-preset-status">
          {activePreset === "custom"
            ? "自定义组合"
            : FONT_PRESETS.find((p) => p.id === activePreset)?.hint}
        </span>
      </div>
      <div className="sn-font-preset-grid" role="group" aria-label="字体风格预设" data-testid="font-preset-group">
        {FONT_PRESETS.map((preset) => {
          const active = activePreset === preset.id
          return (
            <button
              key={preset.id}
              type="button"
              aria-pressed={active}
              data-testid={`font-preset-${preset.id}`}
              className={`sn-font-preset-card${active ? " is-active" : ""}`}
              onClick={() => update(preset.selection)}
            >
              <span className="sn-font-preset-title">
                <span>{preset.label}</span>
                {active ? <span className="sn-font-preset-check" aria-hidden>✓</span> : null}
              </span>
              <span className="sn-font-preset-desc">{preset.hint}</span>
            </button>
          )
        })}
      </div>
    </div>

    <div className="sn-appearance-row sn-appearance-row-stack">
      <div className="sn-appearance-row-head">
        <span className="sn-appearance-label">阅读内容字体</span>
        <span className="sn-appearance-hint">用于教材、对话、报告、试卷、测验、笔记与来源正文</span>
      </div>
      <div className="sn-font-zone-grid">
        <label className="sn-font-field">
          <span className="sn-font-field-label">中文字体</span>
          <select
            className="sn-font-select"
            aria-label="阅读内容中文字体"
            data-testid="font-reading-zh-select"
            value={prefs.readingZhFont}
            onChange={(e) => update({ readingZhFont: e.target.value as ReadingZhFontId })}
          >
            {READING_ZH_FONTS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label className="sn-font-field">
          <span className="sn-font-field-label">英文与数字</span>
          <select
            className="sn-font-select"
            aria-label="阅读内容英文与数字字体"
            data-testid="font-reading-latin-select"
            value={prefs.readingLatinFont}
            onChange={(e) => update({ readingLatinFont: e.target.value as ReadingLatinFontId })}
          >
            {READING_LATIN_FONTS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
      </div>
    </div>

    <div className="sn-appearance-row sn-appearance-row-stack">
      <div className="sn-appearance-row-head">
        <span className="sn-appearance-label">系统界面字体</span>
        <span className="sn-appearance-hint">用于顶栏、侧栏、按钮与标签</span>
      </div>
      <div className="sn-font-zone-grid">
        <label className="sn-font-field">
          <span className="sn-font-field-label">中文字体</span>
          <select
            className="sn-font-select"
            aria-label="系统界面中文字体"
            data-testid="font-ui-zh-select"
            value={prefs.uiZhFont}
            onChange={(e) => update({ uiZhFont: e.target.value as UiZhFontId })}
          >
            {UI_ZH_FONTS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
        <label className="sn-font-field">
          <span className="sn-font-field-label">英文与数字</span>
          <select
            className="sn-font-select"
            aria-label="系统界面英文与数字字体"
            data-testid="font-ui-latin-select"
            value={prefs.uiLatinFont}
            onChange={(e) => update({ uiLatinFont: e.target.value as UiLatinFontId })}
          >
            {UI_LATIN_FONTS.map((opt) => (
              <option key={opt.id} value={opt.id}>
                {opt.label}
              </option>
            ))}
          </select>
        </label>
      </div>
      {needsHarmonyNotice ? (
        <div className="sn-font-harmony-notice" role="status" data-testid="harmonyos-missing-notice">
          <span>
            本机未检测到「鸿蒙黑体（HarmonyOS Sans SC）」，当前已自动回退为文渊黑体，安装后重启生效。
          </span>
          <a
            href={HARMONYOS_DOWNLOAD_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="sn-font-harmony-link"
          >
            前往华为官方资源页下载 ↗
          </a>
        </div>
      ) : null}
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
