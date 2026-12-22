import { Choice } from "./../Choice"
import { useMemo } from "react"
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

  return (
    <div className="sn-cp-card" data-testid="code-palette-settings">
      <div className="sn-cp-head">
        <div className="sn-cp-title-wrap">
          <h4 className="sn-cp-title">代码高亮与配色</h4>
          <p className="sn-cp-desc">用于正文、表格和代码块。可为课程单独指定语言。</p>
        </div>
        <input
          className="sn-cp-enabled" role="switch" type="checkbox"
          aria-label="启用代码配色"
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
          <strong>全局配色方案</strong>
          <div className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>配色切换方式</strong>
            </div>
            <Choice
              className="sn-cp-select"
              aria-label="代码配色切换方式"
              value={settings.theme_mode}
              onChange={(e) => {
                const theme_mode = e.target.value as "auto" | "fixed"
                void updateSettings((prev) => ({ ...prev, theme_mode }))
              }}
            >
              <option value="auto">跟随工作台明暗模式</option>
              <option value="fixed">固定单一配色</option>
            </Choice>
          </div>

          {settings.theme_mode === "auto" ? (
            <>
              <div className="sn-cp-row">
                <div className="sn-cp-row-label">
                  <strong>浅色模式配色</strong>
                </div>
                <Choice
                  className="sn-cp-select"
                  aria-label="浅色代码配色"
                  value={settings.light_theme}
                  onChange={(e) => {
                    const light_theme = e.target.value
                    void updateSettings((prev) => ({ ...prev, light_theme }))
                  }}
                >
                  {lightThemes.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </Choice>
              </div>
              <div className="sn-cp-row">
                <div className="sn-cp-row-label">
                  <strong>深色模式配色</strong>
                </div>
                <Choice
                  className="sn-cp-select"
                  aria-label="深色代码配色"
                  value={settings.dark_theme}
                  onChange={(e) => {
                    const dark_theme = e.target.value
                    void updateSettings((prev) => ({ ...prev, dark_theme }))
                  }}
                >
                  {darkThemes.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </Choice>
              </div>
            </>
          ) : (
            <div className="sn-cp-row">
              <div className="sn-cp-row-label">
                <strong>固定代码配色</strong>
              </div>
              <Choice
                className="sn-cp-select"
                aria-label="固定代码配色"
                value={settings.fixed_theme}
                onChange={(e) => {
                  const fixed_theme = e.target.value
                  void updateSettings((prev) => ({ ...prev, fixed_theme }))
                }}
              >
                {CODE_PALETTE_THEMES.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}（{t.dark ? "深色" : "浅色"}）
                  </option>
                ))}
              </Choice>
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
                      ? `已根据课名识别建议语言：${codeLanguageName(palette.detectedLanguage)}`
                      : "非编程课建议保持默认（不着色行内代码）"}
                  </small>
                </div>
                <Choice
                  className="sn-cp-select"
                  aria-label="当前课程默认代码语言"
                  data-testid="code-palette-course-lang"
                  value={activeRule.enabled ? activeRule.language : "none"}
                  onChange={(e) => {
                    const val = e.target.value
                    if (val === "none") {
                      patchCourseRule({ enabled: false, language: "none" })
                    } else {
                      patchCourseRule({ enabled: true, language: val })
                    }
                  }}
                >
                  <option value="">
                    自动（{palette.detectedLanguage ? codeLanguageName(palette.detectedLanguage) : "不指定"}）
                  </option>
                  <option value="none">关闭本课代码语言规则</option>
                  {CODE_PALETTE_LANGUAGES.map((lang) => (
                    <option key={lang.id} value={lang.id}>
                      {lang.name}
                    </option>
                  ))}
                </Choice>
              </div>

              {activeRule.enabled && (
                <>
                  <div className="sn-cp-row">
                    <div className="sn-cp-row-label">
                      <strong>已有语言标签的代码块</strong>
                    </div>
                    <Choice
                      className="sn-cp-select"
                      aria-label="已有语言代码块策略"
                      value={activeRule.existing_code_policy}
                      onChange={(e) =>
                        patchCourseRule({
                          existing_code_policy: e.target.value as "keep" | "replace",
                        })
                      }
                    >
                      <option value="keep">保留原声明语言（推荐）</option>
                      <option value="replace">统一按本课默认语言高亮</option>
                    </Choice>
                  </div>

                  <label className="sn-cp-row">
                    <div className="sn-cp-row-label">
                      <strong>高亮行内代码与表格内代码</strong>
                    </div>
                    <input
                      type="checkbox"
                      checked={activeRule.inline_enabled}
                      onChange={(e) => patchCourseRule({ inline_enabled: e.target.checked })}
                    />
                  </label>

                  <label className="sn-cp-row">
                    <div className="sn-cp-row-label">
                      <strong>识别正文中无反引号的代码表达式（习题模式）</strong>
                      <small>保守识别如 print(len(x))、df.loc[0:3] 等未包反引号的调用片段，默认关闭</small>
                    </div>
                    <input
                      type="checkbox"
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
              <small>默认采用工作台柔和灰底 + 语法文字着色；也可切为跟随代码主题底色</small>
            </div>
            <Choice
              className="sn-cp-select"
              aria-label="行内代码背景风格"
              value={settings.inline_background}
              onChange={(e) => {
                const inline_background = e.target.value as "surface" | "theme"
                void updateSettings((prev) => ({ ...prev, inline_background }))
              }}
            >
              <option value="surface">工作台柔和底衬（推荐）</option>
              <option value="theme">跟随代码配色底色</option>
            </Choice>
          </div>

          <label className="sn-cp-row">
            <div className="sn-cp-row-label">
              <strong>代码块使用主题背景色</strong>
              <small>仅作用于围栏代码块区域，不影响功能图表</small>
            </div>
            <input
              type="checkbox"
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
              <small>仅对课名明确含 Python / SQL / C++ / Java 等课程自动生效，绝不对非编程课乱猜语言</small>
            </div>
            <input
              type="checkbox"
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
              <small>未设置语言的非编程课程中的无标记代码块仅应用主题基础文字/背景色</small>
            </div>
            <input
              type="checkbox"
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
