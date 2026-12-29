import { useState } from "react"
import { createPortal } from "react-dom"
import { MoreHorizontal } from "lucide-react"
import { StudioKindIcon } from "../icons"
import type { StudioItemKind } from "../studio/studioModel"
import { ForgeFeedActions, type ForgeMenuTarget } from "./ForgeFeedActions"
import { ForgeNoticeBanner } from "./ForgeNoticeBanner"
import type { ForgeFeedItem, ForgeFeedKind } from "./forgeApi"

const KIND_ICONS: Record<ForgeFeedKind, StudioItemKind> = {
  exam_paper: "exam-paper", quiz: "quiz", report: "report", mindmap: "mindmap",
  flashcards: "flashcards", interactive_html: "interactive-html", presentation: "slides",
  audio_overview: "audio", study_book: "study-book",
}

export function FeedKindIcon({ kind, size = 16 }: { kind: ForgeFeedKind; size?: number }) {
  return <StudioKindIcon kind={KIND_ICONS[kind]} size={size} />
}

export function forgeColorTone(kind: string): string {
  if (kind === "exam_paper" || kind === "exam-paper") return "exam"
  if (kind === "interactive_html" || kind === "interactive-html") return "html"
  if (kind === "audio-overview" || kind === "audio_overview") return "audio"
  if (kind === "presentation" || kind === "slides") return "slides"
  if (kind === "study_book" || kind === "study-book") return "book"
  return kind
}

const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
})

function formatTime(iso: string) {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? "" : dateFormat.format(date).replace("/", "-")
}

export function ForgeFeedList({
  notebookId, entries, activeResultId, onOpen, onOpenSource, onChanged, testId = "forge-feed-list",
}: {
  notebookId: string
  entries: readonly ForgeFeedItem[]
  activeResultId?: string | null
  onOpen?: (item: ForgeFeedItem) => void
  onOpenSource?: (id: string) => void
  onChanged?: () => void
  testId?: string
}) {
  const [menu, setMenu] = useState<ForgeMenuTarget>()
  const [exportNotice, setExportNotice] = useState<string | null>(null)
  function openActions(entry: ForgeFeedItem, trigger: HTMLElement, left?: number, top?: number) {
    if (!onOpen || !onOpenSource || !onChanged) return
    const rect = trigger.getBoundingClientRect()
    setMenu({ entry, trigger, left: left ?? rect.left, top: top ?? rect.bottom + 4 })
  }
  return (
    <>
      {exportNotice && <ForgeNoticeBanner tone="error" message={exportNotice} onDismiss={() => setExportNotice(null)} />}
      <ul className="sn-forge-feed-list" data-testid={testId}>
        {entries.map((entry) => (
          <li key={`${entry.kind}:${entry.id}`} className="sn-forge-feed-item-wrap">
            <button type="button" className="sn-forge-feed-item" aria-current={activeResultId === entry.id ? "page" : undefined}
              data-forge-feed-id={entry.id} data-forge-feed-kind={entry.kind} onClick={() => onOpen?.(entry)}
              onContextMenu={(event) => {
                event.preventDefault()
                openActions(entry, event.currentTarget, event.clientX, event.clientY)
              }}
              onKeyDown={(event) => {
                if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) {
                  event.preventDefault()
                  openActions(entry, event.currentTarget)
                }
              }}>
              <span className={`sn-forge-feed-icon sn-forge-tone-${forgeColorTone(entry.kind)}`} aria-hidden="true">
                <FeedKindIcon kind={entry.kind} />
              </span>
              <span className="sn-forge-feed-body">
                <span className="sn-forge-feed-title" title={entry.title}>{entry.title}</span>
                <span className="sn-forge-feed-sub">
                  <span className="sn-forge-feed-description" title={entry.subtitle}>{entry.subtitle}</span>
                  {entry.model && <span className="sn-forge-feed-model" title={entry.model}>{entry.model}</span>}
                  {entry.updated_at && <span className="sn-forge-feed-time">{formatTime(entry.updated_at)}</span>}
                </span>
              </span>
            </button>
            {onOpen && onOpenSource && onChanged && <button type="button" className="sn-forge-feed-more"
              aria-label={`${entry.title}的操作`} aria-haspopup="menu" onClick={(event) => openActions(entry, event.currentTarget)}>
              <MoreHorizontal size={16} aria-hidden="true" />
            </button>}
          </li>
        ))}
      </ul>
      {menu && onOpen && onOpenSource && onChanged && createPortal(
        <ForgeFeedActions key={menu.entry.id} notebookId={notebookId} target={menu} onDismiss={() => setMenu(undefined)}
          onOpen={onOpen} onOpenSource={onOpenSource} onChanged={onChanged} onExportNotice={setExportNotice} />,
        menu.trigger.closest(".sn-workspace") ?? document.body,
      )}
    </>
  )
}
