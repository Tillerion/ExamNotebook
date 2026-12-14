/**
 * Offline language & theme catalog adapted from Tillerion/obsidian-code-palette (MIT License)
 * for ExamNotebook's pure-JS Shiki highlighting engine (zero WASM, zero CDN).
 */
import type { LanguageRegistration, ThemeRegistration } from "shiki/core"

export interface CodeLanguageSpec {
  id: string
  name: string
  aliases: readonly string[]
  load: () => Promise<{ default: LanguageRegistration | LanguageRegistration[] }>
}

export interface CodeThemeSpec {
  id: string
  name: string
  dark: boolean
  load: () => Promise<{ default: ThemeRegistration }>
}

export const CODE_PALETTE_LANGUAGES: readonly CodeLanguageSpec[] = [
  { id: "python", name: "Python", aliases: ["py"], load: () => import("@shikijs/langs/python") },
  { id: "c", name: "C", aliases: ["h"], load: () => import("@shikijs/langs/c") },
  { id: "cpp", name: "C++", aliases: ["c++", "cc", "cxx", "hpp"], load: () => import("@shikijs/langs/cpp") },
  { id: "java", name: "Java", aliases: [], load: () => import("@shikijs/langs/java") },
  { id: "csharp", name: "C#", aliases: ["cs", "c#"], load: () => import("@shikijs/langs/csharp") },
  { id: "javascript", name: "JavaScript", aliases: ["js"], load: () => import("@shikijs/langs/javascript") },
  { id: "typescript", name: "TypeScript", aliases: ["ts"], load: () => import("@shikijs/langs/typescript") },
  { id: "tsx", name: "JSX / TSX", aliases: ["jsx"], load: () => import("@shikijs/langs/tsx") },
  { id: "go", name: "Go", aliases: ["golang"], load: () => import("@shikijs/langs/go") },
  { id: "rust", name: "Rust", aliases: ["rs"], load: () => import("@shikijs/langs/rust") },
  { id: "kotlin", name: "Kotlin", aliases: ["kt", "kts"], load: () => import("@shikijs/langs/kotlin") },
  { id: "swift", name: "Swift", aliases: [], load: () => import("@shikijs/langs/swift") },
  { id: "php", name: "PHP", aliases: [], load: () => import("@shikijs/langs/php") },
  { id: "ruby", name: "Ruby", aliases: ["rb"], load: () => import("@shikijs/langs/ruby") },
  { id: "sql", name: "SQL", aliases: ["sqlite", "mysql", "postgres", "postgresql"], load: () => import("@shikijs/langs/sql") },
  { id: "bash", name: "Bash / Shell", aliases: ["sh", "shell", "zsh"], load: () => import("@shikijs/langs/bash") },
  { id: "powershell", name: "PowerShell", aliases: ["ps", "ps1"], load: () => import("@shikijs/langs/powershell") },
  { id: "bat", name: "Windows Batch", aliases: ["batch", "cmd"], load: () => import("@shikijs/langs/bat") },
  { id: "html", name: "HTML", aliases: ["htm"], load: () => import("@shikijs/langs/html") },
  { id: "css", name: "CSS", aliases: ["scss"], load: () => import("@shikijs/langs/css") },
  { id: "json", name: "JSON", aliases: ["jsonc"], load: () => import("@shikijs/langs/json") },
  { id: "yaml", name: "YAML", aliases: ["yml"], load: () => import("@shikijs/langs/yaml") },
  { id: "toml", name: "TOML", aliases: [], load: () => import("@shikijs/langs/toml") },
  { id: "xml", name: "XML", aliases: [], load: () => import("@shikijs/langs/xml") },
  { id: "markdown", name: "Markdown", aliases: ["md"], load: () => import("@shikijs/langs/markdown") },
  { id: "latex", name: "LaTeX", aliases: ["tex"], load: () => import("@shikijs/langs/latex") },
]

export const CODE_PALETTE_THEMES: readonly CodeThemeSpec[] = [
  { id: "github-light", name: "GitHub Light", dark: false, load: () => import("@shikijs/themes/github-light") },
  { id: "light-plus", name: "VS Code Light+", dark: false, load: () => import("@shikijs/themes/light-plus") },
  { id: "solarized-light", name: "Solarized Light", dark: false, load: () => import("@shikijs/themes/solarized-light") },
  { id: "one-dark-pro", name: "One Dark Pro", dark: true, load: () => import("@shikijs/themes/one-dark-pro") },
  { id: "github-dark", name: "GitHub Dark", dark: true, load: () => import("@shikijs/themes/github-dark") },
  { id: "dark-plus", name: "VS Code Dark+", dark: true, load: () => import("@shikijs/themes/dark-plus") },
  { id: "dracula", name: "Dracula", dark: true, load: () => import("@shikijs/themes/dracula") },
  { id: "nord", name: "Nord", dark: true, load: () => import("@shikijs/themes/nord") },
  { id: "monokai", name: "Monokai", dark: true, load: () => import("@shikijs/themes/monokai") },
  { id: "solarized-dark", name: "Solarized Dark", dark: true, load: () => import("@shikijs/themes/solarized-dark") },
]

/** Functional / embedded diagram & component fences that must NEVER be overridden by code language rules. */
export const FUNCTIONAL_LANGUAGES = new Set([
  "mermaid",
  "chart",
  "charts",
  "echarts",
  "vis-chart",
  "spec",
  "widget",
  "svg",
  "dataview",
  "dataviewjs",
  "tasks",
  "query",
  "button",
  "buttons",
  "base",
  "bases",
  "leaflet",
  "ad-note",
  "ad-info",
  "ad-warning",
  "desmos",
  "plot",
  "table-of-contents",
])

const ALIAS_TO_SPEC = new Map<string, CodeLanguageSpec>()
for (const spec of CODE_PALETTE_LANGUAGES) {
  ALIAS_TO_SPEC.set(spec.id, spec)
  for (const alias of spec.aliases) {
    ALIAS_TO_SPEC.set(alias, spec)
  }
}

const THEME_BY_ID = new Map<string, CodeThemeSpec>()
for (const theme of CODE_PALETTE_THEMES) {
  THEME_BY_ID.set(theme.id, theme)
}

export function findCodeLanguageSpec(raw?: string | null): CodeLanguageSpec | null {
  const cleaned = (raw ?? "").trim().toLowerCase()
  if (!cleaned) return null
  return ALIAS_TO_SPEC.get(cleaned) ?? null
}

export function canonicalCodeLanguage(raw?: string | null): string | null {
  const cleaned = (raw ?? "").trim().toLowerCase()
  if (!cleaned) return null
  if (["text", "txt", "plain", "plaintext", "none"].includes(cleaned)) return "text"
  return ALIAS_TO_SPEC.get(cleaned)?.id ?? null
}

export function codeLanguageName(id?: string | null): string {
  if (!id || id === "none") return "未指定"
  if (id === "text") return "纯文本"
  return ALIAS_TO_SPEC.get(id.toLowerCase())?.name ?? id.toUpperCase()
}

export function findCodeThemeSpec(id?: string | null): CodeThemeSpec | null {
  const cleaned = (id ?? "").trim().toLowerCase()
  return THEME_BY_ID.get(cleaned) ?? null
}

export function codeThemeName(id: string): string {
  return THEME_BY_ID.get(id)?.name ?? id
}

const COURSE_LANG_PATTERNS: ReadonlyArray<readonly [RegExp, string]> = [
  [/\bpython\b|pandas|numpy|pytorch|django|flask/i, "python"],
  [/c\+\+|\bcpp\b/i, "cpp"],
  [/c#|csharp/i, "csharp"],
  [/\btypescript\b/i, "typescript"],
  [/\bjavascript\b|node\.?js/i, "javascript"],
  [/\bjava\b/i, "java"],
  [/\bsql\b|数据库|mysql|postgresql|sqlite|oracle/i, "sql"],
  [/\brust\b/i, "rust"],
  [/\bgolang\b|\bgo\s*语言/i, "go"],
  [/\bkotlin\b/i, "kotlin"],
  [/\bswift\b/i, "swift"],
  [/\bphp\b/i, "php"],
  [/\bruby\b/i, "ruby"],
  [/c\s*语言|c\s*程序设计/i, "c"],
  [/\blinux\b|\bshell\b|\bbash\b/i, "bash"],
  [/\bpowershell\b/i, "powershell"],
  [/\bhtml\b|前端开发|web\s*前端/i, "html"],
]

/**
 * Conservatively detect a course's primary programming language ONLY when the course title
 * unmistakably names a programming language or database/shell subject. Never guesses on Math/Humanities.
 */
export function detectCourseCodeLanguage(courseTitle?: string | null): string | null {
  const title = (courseTitle ?? "").trim()
  if (!title) return null
  for (const [re, lang] of COURSE_LANG_PATTERNS) {
    if (re.test(title)) return lang
  }
  return null
}
