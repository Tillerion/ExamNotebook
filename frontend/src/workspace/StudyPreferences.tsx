import { createContext, useEffect, useMemo, useState, type CSSProperties } from "react"
import { SelectDropdown, type SelectDropdownOption } from "./components"
import {
  FONT_PRESETS,
  HARMONYOS_DOWNLOAD_URL,
  READING_LATIN_FONTS,
  READING_WEIGHT_OPTIONS,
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
  resolveReadingWeight,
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

const READING_ZH_DROPDOWN_OPTIONS: readonly SelectDropdownOption<ReadingZhFontId>[] =
  READING_ZH_FONTS.map((opt) => ({
    value: opt.id,
    label: opt.label,
    tag:
      opt.weightMode === "variable"
        ? "可变"
        : opt.id === "wenyuan-serif"
          ? "原生 500"
          : undefined,
    description: opt.hint,
  }))

const READING_LATIN_DROPDOWN_OPTIONS: readonly SelectDropdownOption<ReadingLatinFontId>[] =
  READING_LATIN_FONTS.map((opt) => ({
    value: opt.id,
    label: opt.label,
    description: opt.hint,
  }))

const UI_ZH_DROPDOWN_OPTIONS: readonly SelectDropdownOption<UiZhFontId>[] =
  UI_ZH_FONTS.map((opt) => ({
    value: opt.id,
    label: opt.label,
    description: opt.hint,
  }))

const UI_LATIN_DROPDOWN_OPTIONS: readonly SelectDropdownOption<UiLatinFontId>[] =
  UI_LATIN_FONTS.map((opt) => ({
    value: opt.id,
    label: opt.label,
    description: opt.hint,
  }))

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
  const resolvedWeight = useMemo(
    () => resolveReadingWeight(prefs.readingZhFont, prefs.readingWeight),
    [prefs.readingZhFont, prefs.readingWeight],
  )

  const previewStyle = useMemo(
    () => getFontPreferenceCssVars(prefs) as CSSProperties,
    [
      prefs.readingZhFont,
      prefs.readingLatinFont,
      prefs.readingWeight,
      prefs.uiZhFont,
      prefs.uiLatinFont,
    ],
  )

  return <>
    <div
      className="sn-study-preview sn-study-text"
      style={previewStyle}
      data-testid="font-live-preview"
    >
      <div className="sn-study-preview-meta" data-testid="font-preview-meta">
        <span>阅读：{readingZhOpt.label} + {readingLatinOpt.label}</span>
        <span>界面：{uiZhOpt.label} + {uiLatinOpt.label}</span>
        <span className="sn-study-preview-badge" data-testid="font-preview-weight-badge">
          {resolvedWeight.effective !== undefined
            ? `正文 ${resolvedWeight.effective} · 粗体 700`
            : "正文默认 · 粗体 700"}
        </span>
      </div>
      <div className="sn-study-preview-h1" data-testid="font-preview-heading">
        供需均衡与比较静态分析（700 粗体标题）
      </div>
      <div className="sn-study-preview-h2" data-testid="font-preview-subheading">
        2.1 均衡价格与弹性测算（600 副标题）
      </div>
      <div className="sn-study-preview-body" data-testid="font-preview-body">
        <p>
          当需求函数 <SafePlainMathContent as="span" content="$Q_d(P) = 100 - 2P$" /> 与供给函数{" "}
          <SafePlainMathContent as="span" content="$Q_s(P) = 20 + 2P$" /> 相等时，市场在{" "}
          <strong>
            均衡点 <SafePlainMathContent as="span" content="$P^* = 20$" />、
            <SafePlainMathContent as="span" content="$Q^* = 60$" />
          </strong>{" "}
          处出清（Equilibrium · 2026 年例题）。生僻字 饕餮、熵增、髀睨 与行内代码{" "}
          <code>dp[i][j]</code> 均保持清晰层次。
        </p>
        <table className="sn-study-preview-table" aria-label="排版对照样表">
          <thead>
            <tr>
              <th scope="col">状态量</th>
              <th scope="col">表达式</th>
              <th scope="col">经济含义</th>
            </tr>
          </thead>
          <tbody>
            <tr>
              <td>超额供给</td>
              <td><SafePlainMathContent as="span" content="$Q_s - Q_d > 0$" /></td>
              <td>价格承压回落至均衡点</td>
            </tr>
            <tr>
              <td>点弹性</td>
              <td><SafePlainMathContent as="span" content="$|\varepsilon| = 2P / Q$" /></td>
              <td>价格微调时的需求敏感度</td>
            </tr>
          </tbody>
        </table>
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
        <div className="sn-font-field">
          <span className="sn-font-field-label">中文字体</span>
          <SelectDropdown
            width="full"
            size="compact"
            ariaLabel="阅读内容中文字体"
            triggerTestId="font-reading-zh-select"
            options={READING_ZH_DROPDOWN_OPTIONS}
            value={prefs.readingZhFont}
            onChange={(readingZhFont) => update({ readingZhFont })}
          />
        </div>
        <div className="sn-font-field">
          <span className="sn-font-field-label">英文与数字</span>
          <SelectDropdown
            width="full"
            size="compact"
            ariaLabel="阅读内容英文与数字字体"
            triggerTestId="font-reading-latin-select"
            options={READING_LATIN_DROPDOWN_OPTIONS}
            value={prefs.readingLatinFont}
            onChange={(readingLatinFont) => update({ readingLatinFont })}
          />
        </div>
      </div>
    </div>

    <div className="sn-reading-weight-row" data-testid="reading-weight-row">
      <div className="sn-reading-weight-copy">
        <div className="sn-reading-weight-head">
          <span className="sn-appearance-label">阅读基准字重</span>
          {prefs.readingWeight !== undefined && (
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-xs"
              data-testid="reading-weight-reset"
              onClick={() => update({ readingWeight: undefined })}
            >
              恢复默认
            </button>
          )}
        </div>
        <span className="sn-appearance-hint">仅调节正文与纯文字表格，不改公式与代码</span>
        <div
          className={`sn-weight-capability-note${resolvedWeight.snapped || resolvedWeight.weightMode === "static-single" ? " is-warn" : ""}`}
          data-testid="reading-weight-capability-note"
        >
          {resolvedWeight.reason}
        </div>
      </div>
      <div className="sn-reading-weight-ctrl">
        <div
          className="sn-segmented sn-appearance-options"
          role="radiogroup"
          aria-label="阅读基准字重"
          data-testid="reading-weight-control"
        >
          {READING_WEIGHT_OPTIONS.map((opt) => {
            const supported = resolvedWeight.supported.includes(opt.value)
            const isChecked =
              resolvedWeight.effective !== undefined
                ? resolvedWeight.effective === opt.value
                : false
            return (
              <button
                key={opt.value}
                type="button"
                role="radio"
                disabled={!supported}
                aria-checked={isChecked}
                data-testid={`reading-weight-${opt.value}`}
                title={
                  supported
                    ? opt.label
                    : `「${readingZhOpt.label}」不提供原生 ${opt.value} 字重（不启用假加粗）`
                }
                className={`sn-segmented-btn${isChecked ? " is-active" : ""}`}
                onClick={() => {
                  if (supported) update({ readingWeight: opt.value })
                }}
              >
                <span>{opt.label}</span>
                <span aria-hidden>{isChecked ? "✓" : ""}</span>
              </button>
            )
          })}
        </div>
      </div>
    </div>

    <div className="sn-appearance-row sn-appearance-row-stack">
      <div className="sn-appearance-row-head">
        <span className="sn-appearance-label">系统界面字体</span>
        <span className="sn-appearance-hint">用于顶栏、侧栏、按钮与标签</span>
      </div>
      <div className="sn-font-zone-grid">
        <div className="sn-font-field">
          <span className="sn-font-field-label">中文字体</span>
          <SelectDropdown
            width="full"
            size="compact"
            ariaLabel="系统界面中文字体"
            triggerTestId="font-ui-zh-select"
            options={UI_ZH_DROPDOWN_OPTIONS}
            value={prefs.uiZhFont}
            onChange={(uiZhFont) => update({ uiZhFont })}
          />
        </div>
        <div className="sn-font-field">
          <span className="sn-font-field-label">英文与数字</span>
          <SelectDropdown
            width="full"
            size="compact"
            ariaLabel="系统界面英文与数字字体"
            triggerTestId="font-ui-latin-select"
            options={UI_LATIN_DROPDOWN_OPTIONS}
            value={prefs.uiLatinFont}
            onChange={(uiLatinFont) => update({ uiLatinFont })}
          />
        </div>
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
