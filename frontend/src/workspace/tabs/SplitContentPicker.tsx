import {
  type KeyboardEvent,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react"
import {
  IconBookOpen,
  IconChat,
  IconChats,
  IconClose,
  IconNote,
  SourceKindIcon,
  StudioKindIcon,
} from "../icons"
import {
  formatErrorMessage,
  formatTimestamp,
  isAbortError,
  listConversations,
  listNotes,
} from "../journal/api"
import type { Conversation, Note } from "../journal/types"
import { getCachedSources, setCachedSources } from "../sources/sourceCache"
import { describeError, listSources } from "../sources/sourcesApi"
import type { SourceItem } from "../sources/types"
import type { StudioItem } from "../studio/studioModel"
import {
  conversationTabId,
  readOnlyNoteTabId,
  sourceTabId,
  type SplitDirection,
  studioTabId,
  type WorkspaceCenterTab,
  type WorkspaceCenterTabInput,
} from "./tabModel"

export type SplitContentSelection =
  | { kind: "existing-tab"; tabId: string }
  | { kind: "tab-input"; input: WorkspaceCenterTabInput }

export interface SplitContentPickerProps {
  notebookId: string
  mode: "enter-split" | "replace-pane"
  direction: SplitDirection
  anchorTabTitle?: string
  excludedTabId?: string | null
  otherPaneTabId?: string | null
  openTabs: readonly WorkspaceCenterTab[]
  studioItems: readonly StudioItem[]
  onSelect: (selection: SplitContentSelection) => void
  onCancel: () => void
}

interface PickerOption {
  key: string
  group: "open" | "sources" | "notes" | "other"
  title: string
  meta?: string
  badge?: string
  icon: "source" | "notes" | "note-readonly" | "conversations" | "conversation" | "studio"
  sourceKind?: SourceItem["kind"]
  studioKind?: StudioItem["iconKind"]
  selection: SplitContentSelection
}

export function SplitContentPicker({
  notebookId,
  mode,
  direction,
  anchorTabTitle,
  excludedTabId,
  otherPaneTabId,
  openTabs,
  studioItems,
  onSelect,
  onCancel,
}: SplitContentPickerProps) {
  const titleId = useId()
  const searchInputRef = useRef<HTMLInputElement>(null)
  const [query, setQuery] = useState("")
  const [sources, setSources] = useState<SourceItem[]>(
    () => getCachedSources(notebookId) ?? [],
  )
  const [notes, setNotes] = useState<Note[]>([])
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const raf = window.requestAnimationFrame(() => {
      searchInputRef.current?.focus()
    })
    return () => window.cancelAnimationFrame(raf)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    const targetNb = notebookId
    const cached = getCachedSources(targetNb)
    if (cached) {
      setSources(cached)
    }
    setLoading(true)
    setLoadError(null)

    Promise.all([
      listSources(targetNb, controller.signal),
      listNotes(targetNb, controller.signal),
      listConversations(targetNb, controller.signal),
    ])
      .then(([sourceList, noteList, convList]) => {
        if (controller.signal.aborted) return
        const scopedSources = sourceList.filter((item) => item.notebook_id === targetNb)
        setCachedSources(targetNb, scopedSources)
        setSources(scopedSources)
        setNotes(noteList.filter((item) => item.notebook_id === targetNb))
        setConversations(convList.filter((item) => item.notebook_id === targetNb))
        setLoading(false)
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbortError(error)) return
        setLoading(false)
        setLoadError(
          describeError(
            error,
            formatErrorMessage(error, "读取课程内容失败，请重试。"),
          ),
        )
      })

    return () => controller.abort()
  }, [notebookId, attempt])

  const options = useMemo(() => {
    const openIds = new Set(openTabs.map((tab) => tab.id))
    const list: PickerOption[] = []

    for (const tab of openTabs) {
      if (tab.id === excludedTabId || tab.kind === "reader-empty" || tab.kind === "start") continue
      const isOtherPane = tab.id === otherPaneTabId
      const baseBadge =
        tab.kind === "notes"
          ? "可编辑"
          : tab.kind === "note-readonly"
            ? "只读"
            : tab.pinned
              ? "固定"
              : "临时"
      list.push({
        key: `open:${tab.id}`,
        group: "open",
        title: tab.title,
        badge: isOtherPane ? "另一侧" : baseBadge,
        icon:
          tab.kind === "source"
            ? "source"
            : tab.kind === "notes"
              ? "notes"
              : tab.kind === "note-readonly"
                ? "note-readonly"
                : tab.kind === "conversations"
                  ? "conversations"
                  : tab.kind === "conversation"
                    ? "conversation"
                    : "studio",
        sourceKind: tab.kind === "source" ? tab.sourceKind : undefined,
        studioKind: tab.kind === "studio" ? tab.studioKind : undefined,
        selection: { kind: "existing-tab", tabId: tab.id },
      })
    }

    for (const src of sources) {
      const tabId = sourceTabId(src.id)
      if (tabId === excludedTabId || openIds.has(tabId)) continue
      list.push({
        key: `source:${src.id}`,
        group: "sources",
        title: src.filename,
        icon: "source",
        sourceKind: src.kind,
        selection: {
          kind: "tab-input",
          input: {
            id: tabId,
            kind: "source",
            notebookId,
            sourceId: src.id,
            sourceKind: src.kind,
            title: src.filename,
            closable: true,
          },
        },
      })
    }

    if (excludedTabId !== "notes" && !openIds.has("notes")) {
      list.push({
        key: "notes-editable",
        group: "notes",
        title: "笔记",
        badge: "可编辑",
        icon: "notes",
        selection: {
          kind: "tab-input",
          input: {
            id: "notes",
            kind: "notes",
            notebookId,
            title: "笔记",
            closable: true,
          },
        },
      })
    }

    for (const note of notes) {
      const tabId = readOnlyNoteTabId(note.id)
      if (tabId === excludedTabId || openIds.has(tabId)) continue
      list.push({
        key: `note-ro:${note.id}`,
        group: "notes",
        title: note.title,
        meta: formatTimestamp(note.updated_at),
        badge: "只读",
        icon: "note-readonly",
        selection: {
          kind: "tab-input",
          input: {
            id: tabId,
            kind: "note-readonly",
            notebookId,
            noteId: note.id,
            title: note.title,
            closable: true,
          },
        },
      })
    }

    if (excludedTabId !== "conversations" && !openIds.has("conversations")) {
      list.push({
        key: "conversations-hub",
        group: "other",
        title: "会话",
        icon: "conversations",
        selection: {
          kind: "tab-input",
          input: {
            id: "conversations",
            kind: "conversations",
            notebookId,
            title: "会话",
            closable: true,
          },
        },
      })
    }

    for (const conv of conversations) {
      const tabId = conversationTabId(conv.id)
      if (tabId === excludedTabId || openIds.has(tabId)) continue
      list.push({
        key: `conv:${conv.id}`,
        group: "other",
        title: conv.title,
        meta: formatTimestamp(conv.updated_at),
        icon: "conversation",
        selection: {
          kind: "tab-input",
          input: {
            id: tabId,
            kind: "conversation",
            notebookId,
            conversationId: conv.id,
            title: conv.title,
            closable: true,
          },
        },
      })
    }

    for (const item of studioItems) {
      const tabId = studioTabId(item.id)
      if (tabId === excludedTabId || openIds.has(tabId)) continue
      list.push({
        key: `studio:${item.id}`,
        group: "other",
        title: item.title,
        icon: "studio",
        studioKind: item.iconKind,
        selection: {
          kind: "tab-input",
          input: {
            id: tabId,
            kind: "studio",
            notebookId,
            studioItemId: item.id,
            studioKind: item.iconKind,
            title: item.title,
            closable: true,
          },
        },
      })
    }

    return list
  }, [
    conversations,
    excludedTabId,
    notebookId,
    notes,
    openTabs,
    otherPaneTabId,
    sources,
    studioItems,
  ])

  const filtered = useMemo(() => {
    const trimmed = query.trim().toLowerCase()
    if (!trimmed) return options
    return options.filter(
      (opt) =>
        opt.title.toLowerCase().includes(trimmed) ||
        (opt.badge && opt.badge.toLowerCase().includes(trimmed)),
    )
  }, [options, query])

  const groups: {
    id: PickerOption["group"]
    label: string
    items: PickerOption[]
  }[] = useMemo(() => {
    const bucket: Record<PickerOption["group"], PickerOption[]> = {
      open: [],
      sources: [],
      notes: [],
      other: [],
    }
    for (const opt of filtered) {
      bucket[opt.group].push(opt)
    }
    const defs: { id: PickerOption["group"]; label: string }[] = [
      { id: "open", label: "已打开标签" },
      { id: "sources", label: "来源" },
      { id: "notes", label: "笔记" },
      { id: "other", label: "会话与 Studio" },
    ]
    return defs
      .filter((d) => bucket[d.id].length > 0)
      .map((d) => ({ ...d, items: bucket[d.id] }))
  }, [filtered])

  const handleDialogKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      onCancel()
    }
  }

  const headingText =
    mode === "enter-split"
      ? `${direction === "horizontal" ? "左右分屏" : "上下分屏"}${anchorTabTitle ? ` · ${anchorTabTitle}` : ""}`
      : "替换窗格内容"

  return (
    <div
      className="sn-backdrop sn-overlay-backdrop"
      data-state="open"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onCancel()
        }
      }}
      onKeyDown={handleDialogKeyDown}
    >
      <div
        className="sn-modal sn-split-picker-modal sn-overlay-modal"
        data-state="open"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="sn-dialog-head">
          <h2 id={titleId} className="sn-split-picker-heading">
            {headingText}
          </h2>
          <button
            type="button"
            className="sn-icon-btn"
            aria-label="取消分屏选择"
            onClick={onCancel}
          >
            <IconClose size={15} />
          </button>
        </div>

        <div className="sn-split-picker-search-wrap">
          <input
            ref={searchInputRef}
            type="search"
            className="sn-input sn-split-picker-search"
            aria-label="筛选对照内容"
            placeholder="筛选标签、来源或笔记…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>

        <div className="sn-split-picker-list-wrap">
          {loadError && (
            <div className="sn-form-error sn-split-picker-error" role="alert">
              <span>{loadError}</span>
              <button
                type="button"
                className="sn-btn sn-btn-secondary sn-btn-xs"
                onClick={() => setAttempt((count) => count + 1)}
              >
                重试
              </button>
            </div>
          )}

          {loading && options.length === 0 ? (
            <div className="sn-empty-inline" role="status">
              正在加载课程内容…
            </div>
          ) : groups.length === 0 ? (
            <div className="sn-empty-inline">
              {query.trim()
                ? "没有匹配的标签、来源或笔记。"
                : "当前课程暂无其他可选内容。"}
            </div>
          ) : (
            groups.map((group) => (
              <div key={group.id} className="sn-split-picker-group">
                <div className="sn-split-picker-group-label">{group.label}</div>
                <ul className="sn-split-picker-list" aria-label={group.label}>
                  {group.items.map((opt) => (
                    <li key={opt.key}>
                      <button
                        type="button"
                        className="sn-split-picker-item"
                        onClick={() => onSelect(opt.selection)}
                      >
                        <span className="sn-split-picker-icon" aria-hidden="true">
                          {opt.icon === "source" ? (
                            opt.sourceKind ? (
                              <SourceKindIcon kind={opt.sourceKind} size={15} />
                            ) : (
                              <IconBookOpen size={15} />
                            )
                          ) : opt.icon === "notes" || opt.icon === "note-readonly" ? (
                            <IconNote size={15} />
                          ) : opt.icon === "conversations" ? (
                            <IconChats size={15} />
                          ) : opt.icon === "conversation" ? (
                            <IconChat size={15} />
                          ) : (
                            <StudioKindIcon
                              kind={opt.studioKind ?? "course-overview"}
                              size={15}
                            />
                          )}
                        </span>
                        <span className="sn-split-picker-title">{opt.title}</span>
                        {opt.meta && (
                          <span className="sn-split-picker-meta sn-mono">
                            {opt.meta}
                          </span>
                        )}
                        {opt.badge && (
                          <span className="sn-split-picker-badge">{opt.badge}</span>
                        )}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ))
          )}
        </div>

        <div className="sn-split-picker-footer">
          <button
            type="button"
            className="sn-btn sn-btn-secondary sn-btn-sm"
            onClick={onCancel}
          >
            取消
          </button>
        </div>
      </div>
    </div>
  )
}
