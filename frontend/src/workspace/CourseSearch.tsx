import { useEffect, useRef, useState } from "react"
import { FileText, MessageSquare, NotebookPen, Search, X, type LucideIcon } from "lucide-react"
import { browseForgeLibrary, type ForgeFeedItem } from "./forge/forgeApi"
import { FeedKindIcon } from "./forge/ForgeFeedList"
import { listNotes } from "./journal/api"
import type { Note } from "./journal/types"

export type CourseLink = {
  title: string
  group: string
  glyph?: React.ReactNode
  icon?: LucideIcon
  keywords?: string
  open: () => void
}

export function CourseSearch({ notebookId, links, openNote, openResult }: {
  notebookId: string
  links: CourseLink[]
  openNote: (id: string) => void
  openResult: (entry: ForgeFeedItem) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [opened, setOpened] = useState(false)
  const [query, setQuery] = useState("")
  const [notes, setNotes] = useState<Note[]>([])
  const [results, setResults] = useState<ForgeFeedItem[]>([])
  const [error, setError] = useState("")
  const [loading, setLoading] = useState(false)
  const term = query.trim().toLowerCase()

  function show() {
    dialog.current?.showModal()
    setOpened(true)
  }

  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.altKey || e.shiftKey || !(e.ctrlKey || e.metaKey)
        || e.key.toLowerCase() !== "k" || document.querySelector('dialog[open], [aria-modal="true"]:not([hidden])')) return
      e.preventDefault()
      show()
    }
    document.addEventListener("keydown", shortcut)
    return () => document.removeEventListener("keydown", shortcut)
  }, [])

  useEffect(() => {
    if (!opened) return
    const controller = new AbortController()
    const { signal } = controller
    listNotes(notebookId, signal).then(items => {
      if (!signal.aborted) setNotes(items)
    }).catch(() => { if (!signal.aborted) setError("暂时无法读取笔记") })
    return () => controller.abort()
  }, [opened, notebookId])

  useEffect(() => {
    if (!opened) return
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true)
    setResults([])
    const timer = setTimeout(() => {
      browseForgeLibrary(notebookId, { search: term, offset: 0, limit: 50 }, signal)
        .then(data => { if (!signal.aborted) setResults(data.items) })
        .catch(() => { if (!signal.aborted) setError("暂时无法读取学习成果") })
        .finally(() => { if (!signal.aborted) setLoading(false) })
    }, 160)
    return () => { clearTimeout(timer); controller.abort() }
  }, [opened, notebookId, term])

  const entries: CourseLink[] = opened ? [
    ...links,
    ...notes.map(n => ({ title: n.title, keywords: n.markdown, group: "笔记", icon: NotebookPen, open: () => openNote(n.id) })),
  ].filter(item => item.title.toLowerCase().includes(term) || item.group.includes(term) ||
    !!item.keywords?.toLowerCase().includes(term)).concat(results.map(item => ({
      title: item.title, group: "成果", glyph: <FeedKindIcon kind={item.kind}/>, open: () => openResult(item),
    }))) : []
  function choose(item: CourseLink) {
    dialog.current?.close()
    item.open()
  }

  return <>
    <button className="sn-course-find" type="button" aria-label="搜索课程内容" aria-keyshortcuts="Control+K Meta+K"
      onClick={show}><Search size={16}/><span>搜索课程内容</span><kbd>Ctrl K</kbd></button>
    <dialog className="sn-course-search" ref={dialog} aria-label="搜索课程内容"
      onClose={() => { setOpened(false); setQuery(""); setResults([]); setNotes([]); setError("") }}
      onClick={e => { if (e.target === e.currentTarget) dialog.current?.close() }}
      onKeyDown={e => {
        if (e.nativeEvent.isComposing) return
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault()
          const items = Array.from(e.currentTarget.querySelectorAll<HTMLElement>("input, .sn-search-list button"))
          const next = items.indexOf(document.activeElement as HTMLElement) + (e.key === "ArrowDown" ? 1 : -1)
          items[(next + items.length) % items.length]?.focus()
        }
      }}>
      <section>
        <input aria-label="搜索关键词" autoFocus value={query} placeholder="资料、对话、笔记、学习成果或工具"
          onChange={e => setQuery(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && !e.nativeEvent.isComposing && entries.length) choose(entries[0]) }} />
        <button type="button" className="sn-icon-btn" aria-label="关闭搜索" onClick={() => dialog.current?.close()}><X size={16}/></button>
        <div className="sn-search-list">
          {entries.map((item, index) => {
            const Icon = item.icon ?? (item.group === "对话" ? MessageSquare : FileText)
            const iconColor = item.group === "对话" ? "var(--sn-icon-blue)" : "var(--sn-accent)"
            return <button key={index} type="button" onClick={() => choose(item)}>
              {item.glyph ?? <Icon size={17} style={{ color: iconColor }} aria-hidden="true"/>}<span>{item.title}</span><small>{item.group}</small>
            </button>
          })}
          {loading ? <p role="status">正在查找学习成果…</p> : !entries.length && <p role="status">当前课程没有匹配内容</p>}
          {results.length === 50 && <p>显示前 50 项成果，输入更具体的名称可缩小范围。</p>}
          {error && <p role="alert">{error}，请重新打开搜索。</p>}
        </div>
      </section>
    </dialog>
  </>
}
