import { storage as scopedStorage } from "../../cloud/client"
import { SaveToNoteDialog } from "../journal/rich/SaveToNoteDialog"
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react"
import { Bookmark, BookMarked, Highlighter, Layers, Sigma, Sparkles } from "lucide-react"
import {
  SelectionActionBar,
  useTextSelection,
  type SelectionAcceptContext,
  type SelectionActionItem,
} from "../selection"
import { createBookmark, createFlashcard, type ForgeTutorAttachment } from "./forgeApi"
import "./forge.css"

export const FORGE_PENDING_PROMPT_KEY = "examnotebook.forge.pendingPrompt"
export const FORGE_PREFILL_EVENT = "examnotebook:forge-prefill-prompt"

export function dispatchForgeTutorPrompt(prompt: string, notebookId?: string, examSelection?: ForgeTutorAttachment, conversationId?: string): void {
  try {
    const payload = JSON.stringify({
      prompt,
      notebookId: notebookId ?? null,
      examSelection,
      conversationId,
    })
    scopedStorage("sessionStorage").setItem(FORGE_PENDING_PROMPT_KEY, payload)
    window.dispatchEvent(
      new CustomEvent(FORGE_PREFILL_EVENT, {
        detail: { prompt, notebookId: notebookId ?? null },
      }),
    )
  } catch {
    // ignore storage restriction
  }
}

export function consumeForgeTutorPrompt(notebookId: string): string | null {
  return consumeForgeTutorDraft(notebookId)?.prompt ?? null
}

export function consumeForgeTutorDraft(notebookId: string, conversationId?: string): { prompt: string; examSelection?: ForgeTutorAttachment } | null {
  try {
    const raw = scopedStorage("sessionStorage").getItem(FORGE_PENDING_PROMPT_KEY)
    if (!raw || !raw.trim()) return null
    try {
      const parsed = JSON.parse(raw) as { prompt?: unknown; notebookId?: unknown; examSelection?: ForgeTutorAttachment; conversationId?: string }
      if (typeof parsed?.prompt === "string" && parsed.prompt.trim()) {
        if (
          typeof parsed.notebookId === "string" &&
          parsed.notebookId &&
          parsed.notebookId !== notebookId
        ) {
          return null
        }
        if (parsed.conversationId && parsed.conversationId !== conversationId) return null
        scopedStorage("sessionStorage").removeItem(FORGE_PENDING_PROMPT_KEY)
        return { prompt: parsed.prompt, examSelection: parsed.examSelection }
      }
    } catch {
      // Legacy plain-text fallback
    }
    scopedStorage("sessionStorage").removeItem(FORGE_PENDING_PROMPT_KEY)
    return { prompt: raw }
  } catch {
    return null
  }
}

export function ReaderTabHost({
  notebookId,
  sourceId,
  sourceTitle,
  onAskTutor,
  onForgeDataChanged,
  children,
}: {
  notebookId: string
  sourceId: string
  sourceTitle: string
  onAskTutor: (prompt: string) => void
  onForgeDataChanged?: () => void
  children: ReactNode
}) {
  const hostRef = useRef<HTMLDivElement>(null)
  return (
    <div ref={hostRef} style={{ height: "100%", width: "100%", position: "relative" }}>
      {children}
      <ReaderSelectionToolbar
        containerRef={hostRef}
        notebookId={notebookId}
        sourceId={sourceId}
        sourceTitle={sourceTitle}
        onAskTutor={onAskTutor}
        onForgeDataChanged={onForgeDataChanged}
      />
    </div>
  )
}

export interface ReaderSelectionToolbarProps {
  containerRef: RefObject<HTMLElement | null>
  notebookId: string
  sourceId?: string
  sourceTitle: string
  onAskTutor: (prompt: string) => void
  onForgeDataChanged?: () => void
}

export function ReaderSelectionToolbar({
  containerRef,
  notebookId,
  sourceId,
  sourceTitle,
  onAskTutor,
  onForgeDataChanged,
}: ReaderSelectionToolbarProps) {
  const shouldAccept = useCallback(({ anchorElement, container }: SelectionAcceptContext) => {
    if (
      anchorElement?.closest(".sn-reader-canvas-stage") &&
      !anchorElement.closest(".pdf-selectable span")
    ) {
      return false
    }
    if (container.querySelector("[data-testid=pdf-annotation-toolbar]")) {
      return false
    }
    return true
  }, [])

  const { selection, dismiss, clearSelection } = useTextSelection({
    containerRef,
    shouldAccept,
  })
  const [feedback, setFeedback] = useState<string | null>(null)
  const [note, setNote] = useState("")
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

  const highlightPage = useMemo(() => {
    if (!selection) return null
    const page = selection.anchorElement?.closest("[data-pdf-page]")
    if (
      page &&
      page.contains(selection.range.endContainer) &&
      page.querySelector("[data-testid^=pdf-annotation-layer]")
    ) {
      return page
    }
    return null
  }, [selection])

  const actions = useMemo<SelectionActionItem[]>(() => {
    const list: SelectionActionItem[] = [
      {
        id: "ask-tutor",
        label: "问导师",
        icon: <Sparkles size={13} />,
        primary: true,
        testId: "reader-sel-ask-btn",
        onSelect: (sel) => {
          const snippet = sel.text
          dismiss()
          onAskTutor(`结合《${sourceTitle}》，请详细讲解这段内容：\n\n> ${snippet}`)
        },
      },
      {
        id: "save-note",
        label: "存为笔记",
        icon: <BookMarked size={13} />,
        testId: "reader-sel-note-btn",
        onSelect: (sel) => {
          setNote(sel.text)
          dismiss()
        },
      },
      {
        id: "bookmark",
        label: "加入收藏",
        icon: <Bookmark size={13} />,
        testId: "reader-sel-bookmark-btn",
        onSelect: (sel) => {
          void createBookmark(notebookId, {
            title: sel.text.slice(0, 36),
            excerpt: sel.text,
            ...(sourceId ? { source_id: sourceId } : {}),
            source_title: sourceTitle,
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
      },
    ]

    if (highlightPage) {
      list.push({
        id: "highlight",
        label: "高亮",
        icon: <Highlighter size={13} />,
        testId: "reader-sel-highlight-btn",
        onSelect: (sel) => {
          highlightPage.dispatchEvent(
            new CustomEvent("reader-highlight", {
              detail: Array.from(sel.range.getClientRects()),
            }),
          )
          clearSelection()
        },
      })
    }

    list.push(
      {
        id: "explain-formula",
        label: "解释公式",
        icon: <Sigma size={13} />,
        testId: "reader-sel-formula-btn",
        onSelect: (sel) => {
          const snippet = sel.text
          dismiss()
          onAskTutor(
            `请逐步推导并解释《${sourceTitle}》中的公式/核心表达，说明每个符号含义与适用条件：\n\n> ${snippet}`,
          )
        },
      },
      {
        id: "flashcard",
        label: "制闪卡",
        icon: <Layers size={13} />,
        testId: "reader-sel-flashcard-btn",
        onSelect: (sel) => {
          void createFlashcard(notebookId, {
            card_type: "qa",
            front: `关于「${sourceTitle}」中的关键片段：${sel.text.slice(0, 60)}`,
            back: sel.text,
            ...(sourceId ? { source_id: sourceId } : {}),
            source_citation: sourceTitle,
          })
            .then(() => {
              setFeedback("已加入闪卡盒")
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
      },
    )

    return list
  }, [
    clearSelection,
    dismiss,
    highlightPage,
    notebookId,
    onAskTutor,
    onForgeDataChanged,
    sourceId,
    sourceTitle,
  ])

  if (note) {
    return (
      <SaveToNoteDialog
        notebookId={notebookId}
        initialTitle={sourceTitle}
        markdown={note}
        onClose={() => setNote("")}
      />
    )
  }

  return (
    <SelectionActionBar
      selection={selection}
      actions={actions}
      onDismiss={dismiss}
      ariaLabel="划词学习工具条"
      testId="reader-selection-toolbar"
      className="sn-selection-toolbar"
      copyTestId="reader-sel-copy-btn"
      feedback={feedback}
    />
  )
}
