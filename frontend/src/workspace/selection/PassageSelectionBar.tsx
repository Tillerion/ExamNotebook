import { useEffect, useMemo, useRef, useState, type RefObject } from "react"
import { Bookmark, BookMarked, Sparkles } from "lucide-react"
import { createBookmark } from "../forge/forgeApi"
import { SaveToNoteDialog } from "../journal/rich/SaveToNoteDialog"
import { SelectionActionBar, type SelectionActionItem } from "./SelectionActionBar"
import { useTextSelection } from "./useTextSelection"

export interface PassageSelectionBarProps {
  containerRef: RefObject<HTMLElement | null>
  notebookId: string
  contextTitle: string
  onAskTutor?: (prompt: string) => void
  onForgeDataChanged?: () => void
  allowBookmark?: boolean
  enabled?: boolean
  excludeSelector?: string
  testId?: string
}

export function PassageSelectionBar({
  containerRef,
  notebookId,
  contextTitle,
  onAskTutor,
  onForgeDataChanged,
  allowBookmark = true,
  enabled = true,
  excludeSelector,
  testId = "passage-selection-toolbar",
}: PassageSelectionBarProps) {
  const { selection, dismiss, clearSelection } = useTextSelection({
    containerRef,
    enabled,
    excludeSelector,
  })
  const [noteMarkdown, setNoteMarkdown] = useState("")
  const [feedback, setFeedback] = useState<string | null>(null)
  const feedbackTimerRef = useRef<number | null>(null)

  useEffect(() => {
    setFeedback(null)
    if (feedbackTimerRef.current !== null) {
      window.clearTimeout(feedbackTimerRef.current)
      feedbackTimerRef.current = null
    }
  }, [selection?.text])

  useEffect(() => {
    return () => {
      if (feedbackTimerRef.current !== null) {
        window.clearTimeout(feedbackTimerRef.current)
      }
    }
  }, [])

  const actions = useMemo<SelectionActionItem[]>(() => {
    const list: SelectionActionItem[] = []

    if (onAskTutor) {
      list.push({
        id: "ask-ai",
        label: "问 AI",
        icon: <Sparkles size={13} />,
        primary: true,
        testId: `${testId}-ask-btn`,
        onSelect: (sel) => {
          const snippet = sel.text
          clearSelection()
          onAskTutor(`结合《${contextTitle}》，请详细讲解这段内容：\n\n> ${snippet}`)
        },
      })
    }

    list.push({
      id: "save-note",
      label: "存为笔记",
      icon: <BookMarked size={13} />,
      testId: `${testId}-note-btn`,
      onSelect: (sel) => {
        setNoteMarkdown(sel.text)
        clearSelection()
      },
    })

    if (allowBookmark) {
      list.push({
        id: "bookmark",
        label: "加入收藏",
        icon: <Bookmark size={13} />,
        testId: `${testId}-bookmark-btn`,
        onSelect: (sel) => {
          void createBookmark(notebookId, {
            title: sel.text.slice(0, 36),
            excerpt: sel.text,
            source_title: contextTitle,
          })
            .then(() => {
              setFeedback("已加入收藏")
              onForgeDataChanged?.()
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
      })
    }

    return list
  }, [
    allowBookmark,
    clearSelection,
    contextTitle,
    dismiss,
    notebookId,
    onAskTutor,
    onForgeDataChanged,
    testId,
  ])

  if (noteMarkdown) {
    return (
      <SaveToNoteDialog
        notebookId={notebookId}
        initialTitle={contextTitle}
        markdown={noteMarkdown}
        onClose={() => setNoteMarkdown("")}
      />
    )
  }

  return (
    <SelectionActionBar
      selection={selection}
      actions={actions}
      onDismiss={dismiss}
      ariaLabel={`${contextTitle}划词操作条`}
      testId={testId}
      copyTestId={`${testId}-copy-btn`}
      feedback={feedback}
    />
  )
}
