import { SheetGrip } from "../journal/ChatSheet"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { useEffect, useRef, useState } from "react"
import { BookMarked, ExternalLink, Loader2, Send, Sparkles, X } from "lucide-react"
import { SafeMarkdownContent } from "../markdown"
import {
  askStudyBookCompanion,
  type BookCompanionTurn,
  type ForgeModelSelection,
} from "./forgeApi"

export interface BookSideCompanionProps {
  notebookId: string
  bookId: string
  bookTitle: string
  chapterId: string
  chapterIndex: number
  chapterTitle: string
  selectedText: string
  sectionTitle: string
  sectionMarkdown: string
  modelSelection: ForgeModelSelection
  initialCompanionConvId?: string | null
  initialCompanionConvTitle?: string | null
  onClose: () => void
  onSaveToNote: (payload: { title: string; markdown: string; userQuestion?: string }) => void
  onOpenConversationById?: (conversationId: string, title?: string) => void
  onCompanionConversationReady?: (convId: string, convTitle: string) => void
}

export function BookSideCompanion({
  notebookId,
  bookId,
  bookTitle,
  chapterId,
  chapterIndex,
  chapterTitle,
  selectedText,
  sectionTitle,
  sectionMarkdown,
  modelSelection,
  initialCompanionConvId = null,
  initialCompanionConvTitle = null,
  onClose,
  onSaveToNote,
  onOpenConversationById,
  onCompanionConversationReady,
}: BookSideCompanionProps) {
  const [turns, setTurns] = useState<BookCompanionTurn[]>([])
  const [input, setInput] = useState("")
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [convId, setConvId] = useState<string | null>(initialCompanionConvId)
  const [convTitle, setConvTitle] = useState<string>(
    initialCompanionConvTitle || `伴读 · ${bookTitle}`,
  )
  const [lastModel, setLastModel] = useState<string>("")
  const bodyRef = useRef<HTMLDivElement>(null)
  const autoAskedKeyRef = useRef<string>("")

  const sendQuestion = async (questionText: string, priorTurns: BookCompanionTurn[]) => {
    const cleanQ = questionText.trim()
    const displayQ = cleanQ || "结合本章语境，用更直观易懂的方式讲透这段内容并举个例子"
    const nextTurns: BookCompanionTurn[] = [...priorTurns, { role: "user", text: displayQ }]
    setTurns(nextTurns)
    setLoading(true)
    setError(null)
    try {
      const res = await askStudyBookCompanion(notebookId, bookId, chapterId, {
        selected_text: selectedText,
        question: cleanQ,
        section_title: sectionTitle,
        section_markdown: sectionMarkdown.slice(0, 4000),
        round_history: priorTurns.slice(-6),
        ...modelSelection,
      })
      setTurns([...nextTurns, { role: "assistant", text: res.answer_markdown }])
      setConvId(res.companion_conversation_id)
      setConvTitle(res.companion_conversation_title)
      setLastModel(res.provider_name ? `${res.provider_name} · ${res.model}` : res.model)
      onCompanionConversationReady?.(res.companion_conversation_id, res.companion_conversation_title)
    } catch (err) {
      setError(err instanceof Error ? err.message : "伴读问答失败，请重试")
    } finally {
      setLoading(false)
    }
  }

  // Whenever selectedText changes, reset this single-round mini-window cleanly and ask immediately
  useEffect(() => {
    const key = `${chapterId}::${selectedText}`
    if (!selectedText.trim() || autoAskedKeyRef.current === key) return
    autoAskedKeyRef.current = key
    setTurns([])
    setInput("")
    setError(null)
    void sendQuestion("", [])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterId, selectedText])

  useEffect(() => {
    if (bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight
    }
  }, [turns, loading])

  const submitFollowup = () => {
    if (loading || !input.trim()) return
    const q = input.trim()
    setInput("")
    void sendQuestion(q, turns)
  }

  const handleSubmitFollowup = (e: React.FormEvent) => {
    e.preventDefault()
    submitFollowup()
  }

  const lastAssistant = [...turns].reverse().find((t) => t.role === "assistant")
  const lastUser = [...turns].reverse().find((t) => t.role === "user")

  return (
    <aside
      className="sn-book-qa-float"
      aria-label="侧边伴读小窗"
      data-testid="book-side-companion"
    >
      <SheetGrip/>
      <div className="sn-book-qa-head">
        <div className="sn-book-qa-head-left">
          <Sparkles size={14} className="sn-book-qa-icon" />
          <span className="sn-book-qa-title">伴读小窗 · 本轮问答</span>
        </div>
        <div className="sn-book-qa-head-right">
          {convId && <span className="sn-book-qa-badge">已静默留档</span>}
          <button
            type="button"
            className="sn-book-icon-btn"
            aria-label="关闭伴读小窗"
            onClick={onClose}
            data-testid="book-companion-close-btn"
          >
            <X size={14} />
          </button>
        </div>
      </div>

      <div className="sn-book-qa-body" ref={bodyRef}>
        <div className="sn-book-qa-quote">
          <span className="sn-book-qa-quote-tag">第 {chapterIndex} 章引用片段</span>
          <p>「{selectedText.length > 180 ? `${selectedText.slice(0, 180)}…` : selectedText}」</p>
        </div>

        {turns.map((t, idx) =>
          t.role === "user" ? (
            <div key={`u-${idx}`} className="sn-book-qa-user">
              {t.text}
            </div>
          ) : (
            <div key={`a-${idx}`} className="sn-book-qa-ai">
              <SafeMarkdownContent content={t.text} />
            </div>
          ),
        )}

        {loading && (
          <div className="sn-book-qa-loading">
            <Loader2 size={14} className="sn-spin" />
            <span>正在结合本章上下文为你解答…</span>
          </div>
        )}

        {error && (
          <div className="sn-book-qa-error" role="alert">
            <span>{error}</span>
            <button
              type="button"
              className="sn-book-qa-retry"
              onClick={() => void sendQuestion(lastUser?.text || "", turns.slice(0, -1))}
            >
              重试
            </button>
          </div>
        )}
      </div>

      <form className="sn-book-qa-foot" onSubmit={handleSubmitFollowup}>
        <div className="sn-book-qa-input-row">
          <AutoGrowTextarea
            className="sn-book-qa-input"
            minRows={1}
            maxRows={4}
            submitOnEnter
            onSubmit={submitFollowup}
            placeholder="围绕这轮继续追问一句…"
            value={input}
            disabled={loading}
            onChange={(e) => setInput(e.target.value)}
            data-testid="book-companion-input"
          />
          <button
            type="submit"
            className="sn-book-qa-send"
            disabled={loading || !input.trim()}
            aria-label="发送追问"
            data-testid="book-companion-send-btn"
          >
            <Send size={13} />
          </button>
        </div>
        <div className="sn-book-qa-meta">
          <span title={lastModel || "仅展示当前这轮问答，不打断阅读"}>
            不离页 · 仅显本轮
          </span>
          <div className="sn-book-qa-meta-ops">
            {lastAssistant && (
              <button
                type="button"
                className="sn-book-qa-link"
                onClick={() =>
                  onSaveToNote({
                    title: `《${bookTitle}》第 ${chapterIndex} 章 · 伴读笔记`,
                    userQuestion: lastUser?.text,
                    markdown: `> 引用自《${bookTitle}》第 ${chapterIndex} 章《${chapterTitle}》\n> ${selectedText}\n\n${lastAssistant.text}`,
                  })
                }
              >
                <BookMarked size={12} />
                <span>存进笔记</span>
              </button>
            )}
            {convId && onOpenConversationById && (
              <button
                type="button"
                className="sn-book-qa-link"
                onClick={() => onOpenConversationById(convId, convTitle)}
              >
                <ExternalLink size={12} />
                <span>查看全部记录</span>
              </button>
            )}
          </div>
        </div>
      </form>
    </aside>
  )
}
