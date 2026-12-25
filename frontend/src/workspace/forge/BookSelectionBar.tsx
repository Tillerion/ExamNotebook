import { useEffect, useMemo, useRef, useState, type RefObject } from "react"
import { Bookmark, BookMarked, Sparkles, Wand2 } from "lucide-react"
import {
  SelectionActionBar,
  useTextSelection,
  type ActiveTextSelection,
  type SelectionActionItem,
} from "../selection"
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

const BOOK_SELECTION_EXCLUDE =
  ".sn-book-quiz-section, .sn-book-fc-section, .sn-book-inline-editor"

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
  const { selection, dismiss, clearSelection } = useTextSelection({
    containerRef,
    excludeSelector: BOOK_SELECTION_EXCLUDE,
    dismissKey,
  })
  const [feedback, setFeedback] = useState<string | null>(null)
  const feedbackTimerRef = useRef<number | null>(null)

  useEffect(() => {
    setFeedback(null)
    if (feedbackTimerRef.current !== null) {
      window.clearTimeout(feedbackTimerRef.current)
      feedbackTimerRef.current = null
    }
  }, [selection?.text, dismissKey])

  useEffect(() => {
    return () => {
      if (feedbackTimerRef.current !== null) {
        window.clearTimeout(feedbackTimerRef.current)
      }
    }
  }, [])

  const blockId = useMemo(() => {
    const blockEl = selection?.anchorElement?.closest<HTMLElement>("[data-book-block-id]")
    return blockEl?.dataset.bookBlockId ?? null
  }, [selection?.anchorElement])

  const buildContext = (sel: ActiveTextSelection): BookSelectionContext => {
    const info = getBlockInfo(blockId)
    return {
      text: sel.text,
      blockId,
      sectionTitle: info.title,
      sectionMarkdown: info.markdown,
    }
  }

  const actions = useMemo<SelectionActionItem[]>(() => {
    const list: SelectionActionItem[] = [
      {
        id: "ask-ai",
        label: "问 AI",
        icon: <Sparkles size={13} />,
        primary: true,
        testId: "book-sel-ask-btn",
        onSelect: (sel) => {
          const ctx = buildContext(sel)
          clearSelection()
          onAskCompanion(ctx)
        },
      },
      {
        id: "save-note",
        label: "存为笔记",
        icon: <BookMarked size={13} />,
        testId: "book-sel-note-btn",
        onSelect: (sel) => {
          const ctx = buildContext(sel)
          clearSelection()
          onSaveToNote(ctx)
        },
      },
      {
        id: "bookmark",
        label: "加入收藏",
        icon: <Bookmark size={13} />,
        testId: "book-sel-bookmark-btn",
        onSelect: (sel) => {
          const snippet = sel.text
          void createBookmark(notebookId, {
            title: `${bookTitle} · 第${chapterIndex}章：${snippet.slice(0, 28)}`,
            excerpt: snippet,
            source_title: `《${bookTitle}》第 ${chapterIndex} 章 · ${chapterTitle}`,
          })
            .then(() => {
              setFeedback("已加入收藏夹")
              onBookmarkSaved?.()
              if (feedbackTimerRef.current !== null) {
                window.clearTimeout(feedbackTimerRef.current)
              }
              feedbackTimerRef.current = window.setTimeout(() => {
                feedbackTimerRef.current = null
                dismiss()
              }, 900)
            })
            .catch(() => dismiss())
        },
      },
    ]

    if (blockId && onRewriteSection) {
      list.push({
        id: "rewrite-section",
        label: "改写本节",
        icon: <Wand2 size={13} />,
        testId: "book-sel-rewrite-btn",
        onSelect: () => {
          clearSelection()
          onRewriteSection(blockId)
        },
      })
    }

    return list
  }, [
    blockId,
    bookTitle,
    chapterIndex,
    chapterTitle,
    clearSelection,
    dismiss,
    getBlockInfo,
    notebookId,
    onAskCompanion,
    onBookmarkSaved,
    onRewriteSection,
    onSaveToNote,
  ])

  return (
    <SelectionActionBar
      selection={selection}
      actions={actions}
      onDismiss={dismiss}
      ariaLabel="书页划词操作条"
      testId="book-selection-toolbar"
      className="sn-book-sel-bar"
      copyTestId="book-sel-copy-btn"
      feedback={feedback}
    />
  )
}
