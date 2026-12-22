import { storage as scopedStorage } from "../../cloud/client"
import { SaveToNoteDialog } from "../journal/rich/SaveToNoteDialog"
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react"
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
  const [selection, setSelection] = useState<{
    text: string
    range: Range
    page: Element | null
    x: number
    y: number
  } | null>(null)
  const [feedback, setFeedback] = useState<string | null>(null)

  useEffect(() => {
    const handleMouseUp = () => {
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
      if(anchor?.parentElement?.closest(".sn-reader-canvas-stage") && !anchor.parentElement.closest(".pdf-selectable span")){
        setSelection(null)
        return
      }
      if (!anchor || !container.contains(anchor) || !container.contains(sel.focusNode) || !container.getClientRects().length || container.querySelector("[data-testid=pdf-annotation-toolbar]")) {
        setSelection(null)
        return
      }
      const range = sel.getRangeAt(0)
      const rect = range.getBoundingClientRect()
      if (!rect || (rect.width === 0 && rect.height === 0)) {
        setSelection(null)
        return
      }
      setFeedback(null)
      const page=anchor.parentElement?.closest("[data-pdf-page]")
      setSelection({
        range:range.cloneRange(),
        page:page?.contains(range.endContainer) && page.querySelector("[data-testid^=pdf-annotation-layer]")?page:null,
        text,
        x: Math.max(16, Math.min(window.innerWidth - 310, rect.left + rect.width / 2 - 140)),
        y: window.innerWidth<640 ? Math.max(8,Math.min(window.innerHeight-164,rect.top>212?rect.top-164:rect.bottom+8)) : Math.max(12,rect.top-52),
      })
    }

    const handleScrollOrKey = () => setSelection(null)
    const outside=(e:PointerEvent)=>{
      if(!(e.target as Element)?.closest(".sn-selection-toolbar"))setSelection(null)
    }
    document.addEventListener("pointerdown",outside,true)
    document.addEventListener("selectionchange", handleMouseUp)
    document.addEventListener("mouseup", handleMouseUp)
    document.addEventListener("keydown", handleScrollOrKey)
    return () => {
      document.removeEventListener("pointerdown",outside,true)
      document.removeEventListener("selectionchange", handleMouseUp)
      document.removeEventListener("mouseup", handleMouseUp)
      document.removeEventListener("keydown", handleScrollOrKey)
    }
  }, [containerRef])

  const [note,setNote]=useState("")
  if(note)return <SaveToNoteDialog notebookId={notebookId} initialTitle={sourceTitle} markdown={note} onClose={()=>setNote("")}/>
  if (!selection) return null

  return (
    <div
      className="sn-selection-toolbar"
      style={{ left: `${selection.x}px`, top: `${selection.y}px` }}
      role="toolbar"
      aria-label="划词学习工具条"
      data-testid="reader-selection-toolbar"
      onPointerDown={e=>e.preventDefault()}
      onMouseDown={(e) => e.preventDefault()}
    >
      {feedback ? (
        <span style={{ padding: "4px 10px", fontSize: "var(--sn-type-meta, 12px)", color: "var(--sn-accent)", fontWeight: 600 }}>
          {feedback}
        </span>
      ) : (
        <>
          <button type="button" onClick={()=>void navigator.clipboard.writeText(selection.text)
            .then(()=>setFeedback("已复制")).catch(()=>setFeedback("请使用系统复制"))}>复制</button>
          <button type="button" onClick={()=>{setNote(selection.text);setSelection(null)}}>笔记</button>
          {selection.page && <button type="button" onClick={()=>{
            selection.page?.dispatchEvent(new CustomEvent("reader-highlight",{detail:Array.from(selection.range.getClientRects())}))
            window.getSelection()?.removeAllRanges()
          }}>高亮</button>}
          <button
            type="button"
            onClick={() => {
              const snippet = selection.text
              setSelection(null)
              onAskTutor(`结合《${sourceTitle}》，请详细讲解这段内容：\n\n> ${snippet}`)
            }}
          >
            问导师
          </button>
          <button
            type="button"
            onClick={() => {
              const snippet = selection.text
              setSelection(null)
              onAskTutor(`请逐步推导并解释《${sourceTitle}》中的公式/核心表达，说明每个符号含义与适用条件：\n\n> ${snippet}`)
            }}
          >
            解释公式
          </button>
          {sourceId && <button
            type="button"
            onClick={() => {
              void createFlashcard(notebookId, {
                card_type: "qa",
                front: `关于「${sourceTitle}」中的关键片段：${selection.text.slice(0, 60)}`,
                back: selection.text,
                source_id: sourceId,
                source_citation: sourceTitle,
              })
                .then(() => {
                  setFeedback("已加入闪卡盒")
                  onForgeDataChanged?.()
                  window.setTimeout(() => setSelection(null), 900)
                })
                .catch(() => setSelection(null))
            }}
          >
            制闪卡
          </button>}
          {sourceId && <button
            type="button"
            onClick={() => {
              void createBookmark(notebookId, {
                title: selection.text.slice(0, 36),
                excerpt: selection.text,
                source_id: sourceId,
                source_title: sourceTitle,
              })
                .then(() => {
                  setFeedback("已加入收藏")
                  onForgeDataChanged?.()
                  window.setTimeout(() => setSelection(null), 900)
                })
                .catch(() => setSelection(null))
            }}
          >
            加入收藏
          </button>}
        </>
      )}
    </div>
  )
}
