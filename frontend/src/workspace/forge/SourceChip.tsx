import { storage as scopedStorage } from "../../cloud/client"
import { useEffect, useState } from "react"
import { BookOpen, FileText } from "lucide-react"
import { SourceKindIcon } from "../icons"
import { getCachedSources, setCachedSources, subscribeSourcesCache } from "../sources/sourceCache"
import { listSources } from "../sources/sourcesApi"
import type { SourceItem, SourceKind } from "../sources/types"

const FORGE_SHOW_SOURCES_KEY = "examnotebook.forge.showSources.v1"
const FORGE_SHOW_SOURCES_EVENT = "examnotebook:forge-show-sources-changed"

export function getForgeShowSources(): boolean {
  try {
    return scopedStorage("localStorage").getItem(FORGE_SHOW_SOURCES_KEY) === "1"
  } catch {
    return false
  }
}

export function setForgeShowSources(next: boolean): void {
  try {
    scopedStorage("localStorage").setItem(FORGE_SHOW_SOURCES_KEY, next ? "1" : "0")
    window.dispatchEvent(new CustomEvent(FORGE_SHOW_SOURCES_EVENT, { detail: next }))
  } catch {
    // ignore storage errors
  }
}

export function useForgeShowSources(): [boolean, (next: boolean) => void] {
  const [show, setShow] = useState<boolean>(() =>
    typeof window !== "undefined" ? getForgeShowSources() : false,
  )

  useEffect(() => {
    const onChange = (ev: Event) => {
      const detail = (ev as CustomEvent<boolean>).detail
      setShow(typeof detail === "boolean" ? detail : getForgeShowSources())
    }
    window.addEventListener(FORGE_SHOW_SOURCES_EVENT, onChange)
    return () => window.removeEventListener(FORGE_SHOW_SOURCES_EVENT, onChange)
  }, [])

  const update = (next: boolean) => {
    setShow(next)
    setForgeShowSources(next)
  }
  return [show, update]
}

export function inferSourceKindFromName(filename: string): SourceKind {
  const lower = filename.trim().toLowerCase()
  if (lower.endsWith(".pdf")) return "pdf"
  if (lower.endsWith(".md") || lower.endsWith(".markdown")) return "markdown"
  if (lower.endsWith(".doc") || lower.endsWith(".docx") || lower.endsWith(".rtf")) return "document"
  if (lower.endsWith(".ppt") || lower.endsWith(".pptx")) return "presentation"
  if (lower.endsWith(".xls") || lower.endsWith(".xlsx") || lower.endsWith(".csv")) return "spreadsheet"
  if (/\.(png|jpe?g|webp|gif|svg|bmp)$/i.test(lower)) return "image"
  return "text"
}

export function compactSourceLabel(raw: string, maxChars = 20): string {
  const cleaned = raw
    .replace(/^（?(?:依据|来源|出自)[:：]\s*/i, "")
    .replace(/）$/i, "")
    .trim()
  if (!cleaned) return "课程资料"
  // Strip common extension for cleaner ChatGPT-style chip display
  const noExt = cleaned.replace(/\.(pdf|md|markdown|docx?|pptx?|xlsx?|txt|csv)(\s|$)/i, "$2")
  if (noExt.length <= maxChars) return noExt
  return `${noExt.slice(0, Math.max(8, maxChars - 1))}…`
}

function normalizeSourceTitleForMatch(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/\.(pdf|md|markdown|docx?|pptx?|xlsx?|txt|csv|epub|html?)$/i, "")
    .replace(/[《》「」『』【】\[\]()（）\s·•—–\-_:：,，.。/\\]+/g, "")
}

/**
 * Best-effort match of a free-form Forge question citation string (e.g.
 * "数据库系统概论(第6版).pdf · P128" or "第5章 数据库完整性") against the
 * current notebook's uploaded sources so SourceChip can open the source in a new tab.
 */
export function resolveSourceIdFromCitation(
  citation: string,
  sources: readonly Pick<SourceItem, "id" | "filename">[],
): string | null {
  const raw = (citation || "").trim()
  if (!raw || sources.length === 0) return null
  const rawLower = raw.toLowerCase()
  const rawNorm = normalizeSourceTitleForMatch(raw)

  // Strip trailing locator parts like " · P128", " 第12页", " §5.2", " (P12)"
  const headPart = raw
    .split(/\s*[·•|｜]\s*/)[0]
    .replace(/\s*(?:第\s*\d+\s*页|[Pp]\.?\s*\d+|§\s*[\d.]+).*$/, "")
    .trim()
  const headLower = headPart.toLowerCase()
  const headNorm = normalizeSourceTitleForMatch(headPart)

  let bestId: string | null = null
  let bestScore = 0

  for (const src of sources) {
    const fn = src.filename.trim()
    if (!fn) continue
    const fnLower = fn.toLowerCase()
    const fnStem = fn.replace(/\.(pdf|md|markdown|docx?|pptx?|xlsx?|txt|csv|epub|html?)$/i, "").toLowerCase()
    const fnNorm = normalizeSourceTitleForMatch(fn)

    let score = 0
    if (rawLower === fnLower || headLower === fnLower) {
      score = 100
    } else if (headLower && fnStem && headLower === fnStem) {
      score = 95
    } else if (fnLower.length >= 3 && rawLower.includes(fnLower)) {
      score = 90 + Math.min(9, fnLower.length / 10)
    } else if (fnStem.length >= 3 && rawLower.includes(fnStem)) {
      score = 80 + Math.min(9, fnStem.length / 10)
    } else if (headNorm.length >= 3 && fnNorm.length >= 3) {
      if (headNorm === fnNorm) {
        score = 88
      } else if (rawNorm.includes(fnNorm)) {
        score = 72 + Math.min(8, fnNorm.length / 10)
      } else if (fnNorm.includes(headNorm) && headNorm.length >= 4) {
        score = 65 + Math.min(8, headNorm.length / 10)
      }
    }

    if (score > bestScore) {
      bestScore = score
      bestId = src.id
    }
  }

  return bestScore >= 65 ? bestId : null
}

/**
 * Lightweight hook returning the current notebook's sources from cache (fetching once if cold)
 * so MistakeBookView / InteractiveQuizView can turn source_citation pills into clickable tab jumps.
 */
export function useNotebookSourcesForCitations(notebookId: string): SourceItem[] {
  const [sources, setSources] = useState<SourceItem[]>(() => getCachedSources(notebookId) ?? [])

  useEffect(() => {
    const syncFromCache = () => {
      const latest = getCachedSources(notebookId)
      if (latest) setSources(latest)
    }
    const cached = getCachedSources(notebookId)
    if (cached) {
      setSources(cached)
      return subscribeSourcesCache(notebookId, syncFromCache)
    }
    setSources([])
    const controller = new AbortController()
    listSources(notebookId, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return
        setCachedSources(notebookId, items)
        setSources(items)
      })
      .catch(() => {})
    const unsub = subscribeSourcesCache(notebookId, syncFromCache)
    return () => {
      controller.abort()
      unsub()
    }
  }, [notebookId])

  return sources
}

// Forge stores a free-text citation, not a versioned locator. Only navigate
// to an explicit PDF page for an unambiguous filename in this notebook.
export function StudySourceLink({ citation, sources, onOpenSource }: {
  citation: string
  sources: readonly SourceItem[]
  onOpenSource?: (sourceId: string, page?: number) => void
}) {
  if (!citation || !onOpenSource) return null
  const name = citation.replace(/^(?:依据|来源|出自)[:：]\s*/, "").trim()
  const match = name.match(/\s*(?:[·•|｜]\s*)?(?:第\s*(\d+)\s*页|[Pp]\.?\s*(\d+))\s*$/)
  const page = Number(match?.[1] ?? match?.[2])
  const head = (match ? name.slice(0, match.index) : name).trim().toLowerCase()
  const exact = sources.filter(s => s.filename.toLowerCase() === head)
  const candidates = exact.length ? exact : sources.filter(s =>
    s.filename.replace(/\.[^.]+$/, "").toLowerCase() === head)
  if (candidates.length !== 1) return null
  const source = candidates[0]
  const target = source.kind === "pdf" && Number.isSafeInteger(page) && page > 0 ? page : undefined
  return <button type="button" className="sn-study-source" title={citation}
    onClick={() => onOpenSource(source.id, target)}>
    <BookOpen size={16} /> 查看原文{target && ` · 第 ${target} 页`}
  </button>
}

export interface SourceChipProps {
  label: string
  fullTitle?: string
  locator?: string | null
  kind?: SourceKind
  sourceId?: string | null
  onOpenSource?: (sourceId: string) => void
  onClick?: () => void
  className?: string
  "data-testid"?: string
}

/**
 * Compact ChatGPT / Perplexity-style source pill: small file icon + truncated title.
 * Clicking jumps to the source locator without stealing visual focus from study content.
 */
export function SourceChip({
  label,
  fullTitle,
  locator,
  kind,
  sourceId,
  onOpenSource,
  onClick,
  className = "",
  ...rest
}: SourceChipProps) {
  const resolvedKind = kind ?? inferSourceKindFromName(fullTitle ?? label)
  const shortText = compactSourceLabel(label, 22)
  const displayText = locator ? `${shortText} · ${locator}` : shortText
  const tooltip = [fullTitle ?? label, locator].filter(Boolean).join(" · ")
  const resolvedClick =
    onClick ?? (sourceId && onOpenSource ? () => onOpenSource(sourceId) : undefined)

  if (resolvedClick) {
    return (
      <button
        type="button"
        className={`sn-source-pill is-clickable ${className}`.trim()}
        title={tooltip}
        onClick={resolvedClick}
        {...rest}
      >
        <span className="sn-source-pill-icon" aria-hidden="true">
          {resolvedKind ? <SourceKindIcon kind={resolvedKind} size={12} /> : <FileText size={12} />}
        </span>
        <span className="sn-source-pill-text">{displayText}</span>
      </button>
    )
  }

  return (
    <span className={`sn-source-pill ${className}`.trim()} title={tooltip} {...rest}>
      <span className="sn-source-pill-icon" aria-hidden="true">
        {resolvedKind ? <SourceKindIcon kind={resolvedKind} size={12} /> : <FileText size={12} />}
      </span>
      <span className="sn-source-pill-text">{displayText}</span>
    </span>
  )
}
