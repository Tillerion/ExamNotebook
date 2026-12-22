import { apiFetch as fetch, storage as scopedStorage } from "../../cloud/client"
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react"
import { detectCourseCodeLanguage, findCodeThemeSpec } from "./codePaletteCatalog"

export interface CourseCodeRule {
  enabled: boolean
  language: string
  existing_code_policy: "keep" | "replace"
  inline_enabled: boolean
  prose_inline_enabled: boolean
}

export interface CodePaletteSettings {
  enabled: boolean
  auto_detect_course_language: boolean
  theme_mode: "auto" | "fixed"
  light_theme: string
  dark_theme: string
  fixed_theme: string
  block_background: boolean
  inline_background: "surface" | "theme"
  global_palette_only: boolean
  course_rules: Record<string, CourseCodeRule>
}

export const DEFAULT_CODE_PALETTE_SETTINGS: CodePaletteSettings = {
  enabled: true,
  auto_detect_course_language: true,
  theme_mode: "auto",
  light_theme: "github-light",
  dark_theme: "one-dark-pro",
  fixed_theme: "one-dark-pro",
  block_background: true,
  inline_background: "surface",
  global_palette_only: false,
  course_rules: {},
}

export const DEFAULT_COURSE_CODE_RULE: CourseCodeRule = {
  enabled: true,
  language: "",
  existing_code_policy: "keep",
  inline_enabled: true,
  prose_inline_enabled: false,
}

const LOCAL_CACHE_KEY = "examnotebook.code_palette_v1"

function readCachedSettings(): CodePaletteSettings {
  if (typeof window === "undefined") return DEFAULT_CODE_PALETTE_SETTINGS
  try {
    const raw = scopedStorage("localStorage").getItem(LOCAL_CACHE_KEY)
    if (!raw) return DEFAULT_CODE_PALETTE_SETTINGS
    const parsed = JSON.parse(raw) as Partial<CodePaletteSettings>
    return {
      ...DEFAULT_CODE_PALETTE_SETTINGS,
      ...parsed,
      course_rules:
        parsed.course_rules && typeof parsed.course_rules === "object"
          ? parsed.course_rules
          : {},
    }
  } catch {
    return DEFAULT_CODE_PALETTE_SETTINGS
  }
}

function writeCachedSettings(settings: CodePaletteSettings): void {
  if (typeof window === "undefined") return
  try {
    scopedStorage("localStorage").setItem(LOCAL_CACHE_KEY, JSON.stringify(settings))
  } catch {
    // ignore storage quota errors
  }
}

export async function fetchCodePaletteSettings(): Promise<CodePaletteSettings> {
  const res = await fetch("/api/v1/settings/code-palette", {
    headers: { Accept: "application/json" },
  })
  if (!res.ok) {
    throw new Error(`加载代码配色设置失败 (${res.status})`)
  }
  const data = (await res.json()) as CodePaletteSettings
  writeCachedSettings(data)
  return data
}

export async function saveCodePaletteSettings(
  settings: CodePaletteSettings,
): Promise<CodePaletteSettings> {
  writeCachedSettings(settings)
  const res = await fetch("/api/v1/settings/code-palette", {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      "X-ExamNotebook-Action": "workspace",
    },
    body: JSON.stringify(settings),
  })
  if (!res.ok) {
    throw new Error(`保存代码配色设置失败 (${res.status})`)
  }
  const saved = (await res.json()) as CodePaletteSettings
  writeCachedSettings(saved)
  return saved
}

export interface ResolvedCodePalette {
  enabled: boolean
  themeId: string
  themeDark: boolean
  blockBackground: boolean
  inlineBackground: "surface" | "theme"
  globalPaletteOnly: boolean
  courseLanguage: string | null
  detectedLanguage: string | null
  existingCodePolicy: "keep" | "replace"
  inlineEnabled: boolean
  proseInlineEnabled: boolean
  activeNotebookId: string | null
  activeNotebookTitle: string | null
  settings: CodePaletteSettings
  saveError?: string
  saving?: boolean
  saved?: boolean
  updateSettings: (updater: (prev: CodePaletteSettings) => CodePaletteSettings) => Promise<void>
}

export function resolveCodePalette(
  settings: CodePaletteSettings,
  activeNotebookId: string | null,
  activeNotebookTitle: string | null,
  isDarkTheme: boolean,
): Omit<ResolvedCodePalette, "settings" | "updateSettings"> {
  const rawThemeId =
    settings.theme_mode === "fixed"
      ? settings.fixed_theme
      : isDarkTheme
        ? settings.dark_theme
        : settings.light_theme
  const themeSpec =
    findCodeThemeSpec(rawThemeId) ??
    findCodeThemeSpec(isDarkTheme ? "one-dark-pro" : "github-light")!

  const detectedLanguage = detectCourseCodeLanguage(activeNotebookTitle)
  const rule = activeNotebookId ? settings.course_rules[activeNotebookId] : undefined

  let courseLanguage: string | null = null
  let existingCodePolicy: "keep" | "replace" = "keep"
  let inlineEnabled = true
  let proseInlineEnabled = false

  if (settings.enabled) {
    if (rule) {
      existingCodePolicy = rule.existing_code_policy
      inlineEnabled = rule.enabled && rule.inline_enabled
      proseInlineEnabled = rule.enabled && rule.prose_inline_enabled
      if (!rule.enabled || rule.language === "none" || rule.language === "text") {
        courseLanguage = null
      } else if (rule.language) {
        courseLanguage = rule.language
      } else if (settings.auto_detect_course_language) {
        courseLanguage = detectedLanguage
      }
    } else if (settings.auto_detect_course_language) {
      courseLanguage = detectedLanguage
    }
  }

  return {
    enabled: settings.enabled,
    themeId: themeSpec.id,
    themeDark: themeSpec.dark,
    blockBackground: settings.block_background,
    inlineBackground: settings.inline_background,
    globalPaletteOnly: settings.global_palette_only,
    courseLanguage,
    detectedLanguage,
    existingCodePolicy,
    inlineEnabled: settings.enabled && inlineEnabled,
    proseInlineEnabled: settings.enabled && Boolean(courseLanguage) && proseInlineEnabled,
    activeNotebookId,
    activeNotebookTitle,
  }
}

const DEFAULT_RESOLVED: ResolvedCodePalette = {
  ...resolveCodePalette(DEFAULT_CODE_PALETTE_SETTINGS, null, null, false),
  settings: DEFAULT_CODE_PALETTE_SETTINGS,
  updateSettings: async () => {},
}

const CodePaletteContext = createContext<ResolvedCodePalette>(DEFAULT_RESOLVED)

export function CodePaletteProvider({
  activeNotebookId,
  activeNotebookTitle,
  isDarkTheme,
  children,
}: {
  activeNotebookId: string | null
  activeNotebookTitle: string | null
  isDarkTheme: boolean
  children: ReactNode
}) {
  const [settings, setSettings] = useState<CodePaletteSettings>(() => readCachedSettings())

  const [saveError, setSaveError] = useState("")
  const [saving,setSaving] = useState(false)
  const current = useRef(settings)
  const revision = useRef(0)
  const queue = useRef(Promise.resolve())
  useEffect(() => {
    let cancelled = false
    void fetchCodePaletteSettings().then(remote => {
      if (cancelled || revision.current) return
      current.current = remote
      setSettings(remote)
    }).catch(() => {
      if (!cancelled && !revision.current) setSaveError("无法读取配色，当前为本机缓存。重新打开工作台可再次读取。")
    })
    return () => { cancelled = true }
  }, [])

  // React can defer state updaters. Serialize writes and never let an older
  // acknowledgement replace a newer course rule or theme selection.
  const updateSettings = useCallback((updater: (prev: CodePaletteSettings) => CodePaletteSettings) => {
    const next = updater(current.current)
    const id = ++revision.current
    current.current = next
    setSettings(next)
    setSaveError("")
    setSaving(true)
    queue.current = queue.current.then(async () => {
      try {
        const saved = await saveCodePaletteSettings(next)
        if (revision.current !== id) return
        current.current = saved
        setSettings(saved)
      } catch {
        if (revision.current === id) setSaveError("配色未保存，当前预览已保留。")
      } finally {
        if (revision.current === id) setSaving(false)
      }
    })
    return queue.current
  }, [])

  const value = useMemo<ResolvedCodePalette>(
    () => ({
      ...resolveCodePalette(settings, activeNotebookId, activeNotebookTitle, isDarkTheme),
      settings, saveError, saving, saved: revision.current > 0 && !saving && !saveError,
      updateSettings,
    }),
    [settings, saveError, saving, activeNotebookId, activeNotebookTitle, isDarkTheme, updateSettings],
  )

  return <CodePaletteContext.Provider value={value}>{children}</CodePaletteContext.Provider>
}

export function useCodePalette(): ResolvedCodePalette {
  return useContext(CodePaletteContext)
}
