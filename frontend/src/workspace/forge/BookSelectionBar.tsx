import { useEffect, useState, type RefObject } from "react"
import { Bookmark, BookMarked, Sparkles, Wand2 } from "lucide-react"
import { createBookmark } from "./forgeApi"

export interface BookSelectionContext {
  text: string
  blockId: string | null
  sectionTitle: string
  sectionMarkdown: string
}

export interface BookSelectionBarProps {
  containerRef: RefObject<HTMLElement | null>
  notebookId: string
  bookTitle: string
  chapterIndex: number
  chapterTitle: string
  getBlockInfo: (blockId: string | null) => { title: string; markdown: string }
  onAskCompanion: (ctx: BookSelectionContext) => void
  onSaveToNote: (ctx: BookSelectionContext) => void
  onRewriteSection?: (blockId: string) => void
  onBookmarkSaved?: () => void
  dismissKey?: string | number
}

export function BookSelectionBar({
  containerRef,
  notebookId,
  bookTitle,
  chapterIndex,
  chapterTitle,
  getBlockInfo,
  onAskCompanion,
  onSaveToNote,
  onRewriteSection,
  onBookmarkSaved,
  dismissKey,
}: BookSelectionBarProps) {
  const [selection, setSelection] = useState<{
    text: string
    blockId: string | null
    x: number
    y: number
  } | null>(null)
  const [feedback, setFeedback] = useState<string | null>(null)

  useEffect(() => {
    setSelection(null)
  }, [dismissKey])

  useEffect(() => {
    const updateFromSelection = () => {
      const container = containerRef.current
      if (!container) return
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed) {
        setSelection(null)
        return
      }
      const text = sel.toString().trim()
      if (text.length < 2 || text.length > 2000) {
        setSelection(null)
        return
      }
      const anchor = sel.anchorNode
      if (!anchor || !container.contains(anchor)) {
        setSelection(null)
        return
      }
      const anchorEl = anchor.nodeType === Node.ELEMENT_NODE
        ? (anchor as HTMLElement)
        : anchor.parentElement
      // Skip selections inside interactive inputs, textareas, quiz/flashcard controls, or companion pane
      if (
        anchorEl?.closest(
          "input, textarea, button, .sn-book-quiz-section, .sn-book-fc-section, .sn-book-qa-float, .sn-book-inline-editor",
        )
      ) {
        setSelection(null)
        return
      }
      const range = sel.getRangeAt(0)
      const rect = range.getBoundingClientRect()
      if (!rect || (rect.width === 0 && rect.height === 0)) {
        setSelection(null)
        return
      }
      const blockEl = anchorEl?.closest<HTMLElement>("[data-book-block-id]")
      const blockId = blockEl?.dataset.bookBlockId ?? null
      setFeedback(null)
      setSelection({
        text,
        blockId,
        x: Math.max(16, Math.min(window.innerWidth - 360, rect.left + rect.width / 2 - 165)),
        y: Math.max(12, rect.top - 46),
      })
    }

    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setSelection(null)
    }
    const handleScroll = () => setSelection(null)

    document.addEventListener("mouseup", updateFromSelection)
    document.addEventListener("keydown", handleKey)
    const scroller = containerRef.current
    scroller?.addEventListener("scroll", handleScroll, { passive: true })
    return () => {
      document.removeEventListener("mouseup", updateFromSelection)
      document.removeEventListener("keydown", handleKey)
      scroller?.removeEventListener("scroll", handleScroll)
    }
  }, [containerRef])

  if (!selection) return null

  const buildContext = (): BookSelectionContext => {
    const info = getBlockInfo(selection.blockId)
    return {
      text: selection.text,
      blockId: selection.blockId,
      sectionTitle: info.title,
      sectionMarkdown: info.markdown,
    }
  }

  return (
    <div
      className="sn-book-sel-bar"
      style={{ left: `${selection.x}px`, top: `${selection.y}px` }}
      role="toolbar"
      aria-label="书页划词操作条"
      data-testid="book-selection-toolbar"
      onMouseDown={(e) => e.preventDefault()}
    >
      {feedback ? (
        <span className="sn-book-sel-feedback">{feedback}</span>
      ) : (
        <>
          <button
            type="button"
            className="is-primary"
            onClick={() => {
              const ctx = buildContext()
              setSelection(null)
              window.getSelection?.()?.removeAllRanges()
              onAskCompanion(ctx)
            }}
            data-testid="book-sel-ask-btn"
          >
            <Sparkles size={12} />
            <span>问 AI</span>
          </button>
          <button
            type="button"
            onClick={() => {
              const ctx = buildContext()
              setSelection(null)
              window.getSelection?.()?.removeAllRanges()
              onSaveToNote(ctx)
            }}
            data-testid="book-sel-note-btn"
          >
            <BookMarked size={12} />
            <span>存为笔记</span>
          </button>
          <button
            type="button"
            onClick={() => {
              const snippet = selection.text
              void createBookmark(notebookId, {
                title: `${bookTitle} · 第${chapterIndex}章：${snippet.slice(0, 28)}`,
                excerpt: snippet,
                source_title: `《${bookTitle}》第 ${chapterIndex} 章 · ${chapterTitle}`,
              })
                .then(() => {
                  setFeedback("已加入收藏夹")
                  onBookmarkSaved?.()
                  window.setTimeout(() => setSelection(null), 900)
                })
                .catch(() => setSelection(null))
            }}
            data-testid="book-sel-bookmark-btn"
          >
            <Bookmark size={12} />
            <span>加入收藏</span>
          </button>
          {selection.blockId && onRewriteSection && (
            <button
              type="button"
              onClick={() => {
                const bid = selection.blockId!
                setSelection(null)
                window.getSelection?.()?.removeAllRanges()
                onRewriteSection(bid)
              }}
              data-testid="book-sel-rewrite-btn"
            >
              <Wand2 size={12} />
              <span>改写本节</span>
            </button>
          )}
        </>
      )}
    </div>
  )
}
