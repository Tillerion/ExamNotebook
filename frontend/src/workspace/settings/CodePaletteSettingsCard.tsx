import { useMemo } from "react"
import { SelectDropdown, SettingSwitch, type SelectDropdownOption } from "../components"
import { CodeBlockView } from "../markdown/CodeBlockView"
import {
  CODE_PALETTE_LANGUAGES,
  CODE_PALETTE_THEMES,
  codeLanguageName,
} from "../markdown/codePaletteCatalog"
import {
  DEFAULT_COURSE_CODE_RULE, DEFAULT_CODE_PALETTE_SETTINGS,
  useCodePalette,
  type CourseCodeRule,
} from "../markdown/codePaletteContext"
import { HighlightedInlineCode } from "../markdown/HighlightedInlineCode"
import "./code-palette-settings.css"

const PREVIEW_SAMPLES: Record<string, { block: string; inlineA: string; inlineB: string }> = {
  python: {
    block:
      'def top_cities(df, threshold=1500):\n    # 按城市汇总销售额\n    clean = df.fillna({"discount": 1.0})\n    return clean[clean["amount"] >= threshold].groupby("city")["amount"].sum()',
    inlineA: "df.loc[0:3]",
    inlineB: "a[::-1]",
  },
  sql: {
    block:
      "SELECT city, SUM(amount) AS total_sales\nFROM orders\nWHERE discount IS NOT NULL\nGROUP BY city\nORDER BY total_sales DESC;",
    inlineA: "SELECT * FROM orders",
    inlineB: "GROUP BY city",
  },
  cpp: {
    block:
      '#include <vector>\nint sum_even(const std::vector<int>& nums) {\n    // 统计偶数之和\n    int total = 0;\n    for (int x : nums) if (x % 2 == 0) total += x;\n    return total;\n}',
    inlineA: "std::vector<int>",
    inlineB: "nums.push_back(42)",
  },
  java: {
    block:
      'public class ScoreStats {\n    public static double avg(int[] scores) {\n        int sum = 0;\n        for (int s : scores) sum += s;\n        return (double) sum / scores.length;\n    }\n}',
    inlineA: "List<String>",
    inlineB: "Math.max(a, b)",
  },
  javascript: {
    block:
      'export function groupByCity(rows) {\n  // 按城市聚合\n  return rows.reduce((acc, r) => {\n    acc[r.city] = (acc[r.city] ?? 0) + r.amount;\n    return acc;\n  }, {});\n}',
    inlineA: "rows.filter(r => r.ok)",
    inlineB: "Object.entries(acc)",
  },
}

export function CodePaletteSettingsCard() {
  const palette = useCodePalette()
  const { settings, updateSettings, activeNotebookId, activeNotebookTitle } = palette

  const activeRule: CourseCodeRule = useMemo(() => {
    if (!activeNotebookId) return DEFAULT_COURSE_CODE_RULE
    return settings.course_rules[activeNotebookId] ?? DEFAULT_COURSE_CODE_RULE
  }, [activeNotebookId, settings.course_rules])

  const previewLang = palette.courseLanguage || "python"
  const sample = PREVIEW_SAMPLES[previewLang] ?? PREVIEW_SAMPLES.python

  const patchCourseRule = (patch: Partial<CourseCodeRule>) => {
    if (!activeNotebookId) return
    void updateSettings((prev) => {
      const current = prev.course_rules[activeNotebookId] ?? DEFAULT_COURSE_CODE_RULE
      return {
        ...prev,
        course_rules: {
          ...prev.course_rules,
          [activeNotebookId]: { ...current, ...patch },
        },
      }
    })
  }

  const lightThemes = CODE_PALETTE_THEMES.filter((t) => !t.dark)
  const darkThemes = CODE_PALETTE_THEMES.filter((t) => t.dark)

  const themeModeOptions: SelectDropdownOption<"auto" | "fixed">[] = [
    { value: "auto", label: "跟随工作台明暗模式" },
    { value: "fixed", label: "固定单一配色" },
  ]
  const lightThemeOptions: SelectDropdownOption<string>[] = lightThemes.map((t) => ({
    value: t.id,
    label: t.name,
  }))
  const darkThemeOptions: SelectDropdownOption<string>[] = darkThemes.map((t) => ({
    value: t.id,
    label: t.name,
  }))
  const fixedThemeOptions: SelectDropdownOption<string>[] = CODE_PALETTE_THEMES.map((t) => ({
    value: t.id,
    label: `${t.name}（${t.dark ? "深色" : "浅色"}）`,
  }))
  const courseLangOptions: SelectDropdownOption<string>[] = [
    {
      value: "",
      label: `自动（${palette.detectedLanguage ? codeLanguageName(palette.detectedLanguage) : "不指定"}）`,
    },
    { value: "none", label: "关闭本课代码语言规则" },
    ...CODE_PALETTE_LANGUAGES.map((lang) => ({ value: lang.id, label: lang.name })),
  ]
  const existingPolicyOptions: SelectDropdownOption<"keep" | "replace">[] = [
    { value: "keep", label: "保留原声明语言", tag: "推荐" },
    { value: "replace", label: "统一按本课默认语言高亮" },
  ]
  const inlineBgOptions: SelectDropdownOption<"surface" | "theme">[] = [
    { value: "surface", label: "工作台柔和底衬", tag: "推荐" },
    { value: "theme", label: "跟随代码配色底色" },
  ]

  return (
    <div className="sn-cp-card sn-setting-page" data-testid="code-palette-settings">
      <div className="sn-cp-head">
        <div className="sn-cp-title-wrap">
          <h4 className="sn-cp-title">代码高亮与配色</h4>
          <p className="sn-cp-desc">作用于正文、表格与代码块，支持按课程指定语言</p>
        </div>
        <SettingSwitch
          className="sn-cp-enabled"
          aria-label="启用代码配色"
          testId="code-palette-enabled-switch"
          checked={settings.enabled}
          onChange={(e) => {
            const enabled = e.target.checked
            void updateSettings((prev) => ({ ...prev, enabled }))
          }}
        />
      </div>

      {palette.saveError && <p className="sn-form-error" role="alert">{palette.saveError}
        {palette.saveError.startsWith("配色未保存") && <button className="sn-btn" onClick={() => void updateSettings(prev => prev)}>重试保存</button>}
      </p>}
      {settings.enabled && (
        <div className="sn-cp-grid">
          <div className="sn-cp-preview-box" data-testid="code-palette-preview">
            <CodeBlockView
              code={sample.block}
              language={previewLang}
              themeIdOverride={palette.themeId}
              blockBackgroundOverride={palette.blockBackground}
            />
            <p className="sn-cp-preview-inline">
              比较{" "}
              <HighlightedInlineCode
                languageOverride={previewLang}
                themeIdOverride={palette.themeId}
                inlineBackgroundOverride={palette.inlineBackground}
              >
                {sample.inlineA}
              </HighlightedInlineCode>{" "}
              与{" "}
              <HighlightedInlineCode
                languageOverride={previewLang}
                themeIdOverride={palette.themeId}
                inlineBackgroundOverride={palette.inlineBackground}
              >
                {sample.inlineB}
              </HighlightedInlineCode>{" "}
              的索引边界。
            </p>
          </div>
          <strong className="sn-cp-group-title">全局配色方案</strong>
          <div className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>配色切换方式</strong>
            </div>
            <SelectDropdown<"auto" | "fixed">
              ariaLabel="代码配色切换方式"
              options={themeModeOptions}
              value={settings.theme_mode}
              onChange={(theme_mode) => {
                void updateSettings((prev) => ({ ...prev, theme_mode }))
              }}
            />
          </div>

          {settings.theme_mode === "auto" ? (
            <>
              <div className="sn-cp-row">
                <div className="sn-cp-row-label">
                  <strong>浅色模式配色</strong>
                </div>
                <SelectDropdown<string>
                  ariaLabel="浅色代码配色"
                  options={lightThemeOptions}
                  value={settings.light_theme}
                  onChange={(light_theme) => {
                    void updateSettings((prev) => ({ ...prev, light_theme }))
                  }}
                />
              </div>
              <div className="sn-cp-row">
                <div className="sn-cp-row-label">
                  <strong>深色模式配色</strong>
                </div>
                <SelectDropdown<string>
                  ariaLabel="深色代码配色"
                  options={darkThemeOptions}
                  value={settings.dark_theme}
                  onChange={(dark_theme) => {
                    void updateSettings((prev) => ({ ...prev, dark_theme }))
                  }}
                />
              </div>
            </>
          ) : (
            <div className="sn-cp-row">
              <div className="sn-cp-row-label">
                <strong>固定代码配色</strong>
              </div>
              <SelectDropdown<string>
                ariaLabel="固定代码配色"
                options={fixedThemeOptions}
                value={settings.fixed_theme}
                onChange={(fixed_theme) => {
                  void updateSettings((prev) => ({ ...prev, fixed_theme }))
                }}
              />
            </div>
          )}

          {activeNotebookId && (
            <details className="sn-code-advanced" data-testid="code-palette-course-rule">
              <summary>
                <strong style={{ fontSize: "calc(12.5px * var(--sn-scale, 1))" }}>
                  课程规则 · {activeNotebookTitle || "当前课程"}
                </strong>
                <span className="sn-cp-course-badge">
                  当前生效：{palette.courseLanguage ? codeLanguageName(palette.courseLanguage) : "未启用（纯文本）"}
                </span>
              </summary>

              <div className="sn-cp-row">
                <div className="sn-cp-row-label">
                  <strong>默认代码语言</strong>
                  <small>
                    {palette.detectedLanguage
                      ? `已按课名识别建议语言：${codeLanguageName(palette.detectedLanguage)}`
                      : "非编程课建议保持默认"}
                  </small>
                </div>
                <SelectDropdown<string>
                  ariaLabel="当前课程默认代码语言"
                  triggerTestId="code-palette-course-lang"
                  options={courseLangOptions}
                  value={activeRule.enabled ? activeRule.language : "none"}
                  onChange={(val) => {
                    if (val === "none") {
                      patchCourseRule({ enabled: false, language: "none" })
                    } else {
                      patchCourseRule({ enabled: true, language: val })
                    }
                  }}
                />
              </div>

              {activeRule.enabled && (
                <>
                  <div className="sn-cp-row">
                    <div className="sn-cp-row-label">
                      <strong>已有语言标签的代码块</strong>
                    </div>
                    <SelectDropdown<"keep" | "replace">
                      ariaLabel="已有语言代码块策略"
                      options={existingPolicyOptions}
                      value={activeRule.existing_code_policy}
                      onChange={(existing_code_policy) =>
                        patchCourseRule({ existing_code_policy })
                      }
                    />
                  </div>

                  <label className="sn-cp-row">
                    <div className="sn-cp-row-label">
                      <strong>高亮行内代码与表格内代码</strong>
                    </div>
                    <SettingSwitch
                      checked={activeRule.inline_enabled}
                      onChange={(e) => patchCourseRule({ inline_enabled: e.target.checked })}
                    />
                  </label>

                  <label className="sn-cp-row">
                    <div className="sn-cp-row-label">
                      <strong>识别正文无反引号代码表达式</strong>
                      <small>保守识别如 print(len(x)) 等习题片段，默认关闭</small>
                    </div>
                    <SettingSwitch
                      checked={activeRule.prose_inline_enabled}
                      onChange={(e) =>
                        patchCourseRule({ prose_inline_enabled: e.target.checked })
                      }
                    />
                  </label>
                </>
              )}
            </details>
          )}

          <details className="sn-code-advanced">
            <summary>高级规则 · 识别与背景</summary>
          <div className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>行内代码背景风格</strong>
              <small>默认柔和底衬配语法色，也可随代码主题底色</small>
            </div>
            <SelectDropdown<"surface" | "theme">
              ariaLabel="行内代码背景风格"
              options={inlineBgOptions}
              value={settings.inline_background}
              onChange={(inline_background) => {
                void updateSettings((prev) => ({ ...prev, inline_background }))
              }}
            />
          </div>

          <label className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>代码块使用主题背景色</strong>
              <small>仅作用于围栏代码块，不影响图表</small>
            </div>
            <SettingSwitch
              checked={settings.block_background}
              onChange={(e) => {
                const block_background = e.target.checked
                void updateSettings((prev) => ({ ...prev, block_background }))
              }}
            />
          </label>

          <label className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>自动识别明确编程课语言</strong>
              <small>仅对 Python / SQL / C++ / Java 等课程自动生效</small>
            </div>
            <SettingSwitch
              checked={settings.auto_detect_course_language}
              onChange={(e) => {
                const auto_detect_course_language = e.target.checked
                void updateSettings((prev) => ({ ...prev, auto_detect_course_language }))
              }}
            />
          </label>

          <label className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>全局纯配色兜底（不猜语言）</strong>
              <small>非编程课无标记代码块仅应用基础主题色</small>
            </div>
            <SettingSwitch
              checked={settings.global_palette_only}
              onChange={(e) => {
                const global_palette_only = e.target.checked
                void updateSettings((prev) => ({ ...prev, global_palette_only }))
              }}
            />
          </label>

          </details>
        </div>
      )}
    </div>
  )
}

export function CodePaletteFooter() {
  const { updateSettings, saveError, saving, saved } = useCodePalette()
  return <>
    <span role="status">{saveError ? "配色异常" : saving ? "正在保存…" : saved ? "已保存到工作区" : "修改后自动保存"}</span>
    <button className="sn-btn" title="保留各课程语言规则" onClick={() => void updateSettings(prev => ({
      ...DEFAULT_CODE_PALETTE_SETTINGS, course_rules:prev.course_rules,
    }))}>恢复全局默认配色</button>
  </>
}
