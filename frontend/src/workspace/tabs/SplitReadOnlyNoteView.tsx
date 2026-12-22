import { HotPreview } from "../HotPreview"
import { useEffect, useRef, useState } from "react"
import { IconRefresh } from "../icons"
import {
  formatErrorMessage,
  formatTimestamp,
  getNote,
  isAbortError,
} from "../journal/api"
import { RichMarkdownDocument } from "../journal/v4/RichMarkdownDocument"
import type { Note } from "../journal/types"
import "../journal/journal.css"

export interface SplitReadOnlyNoteViewProps {
  notebookId: string
  noteId: string
  initialTitle?: string
  onResolvedTitle?: (title: string) => void
}

interface ReadOnlyNoteState {
  notebookId: string
  noteId: string
  note: Note | null
  loading: boolean
  error: string | null
}

export function SplitReadOnlyNoteView({
  notebookId,
  noteId,
  initialTitle = "保存笔记",
  onResolvedTitle,
}: SplitReadOnlyNoteViewProps) {
  const [state, setState] = useState<ReadOnlyNoteState>({
    notebookId,
    noteId,
    note: null,
    loading: Boolean(notebookId && noteId),
    error: null,
  })
  const [attempt, setAttempt] = useState(0)
  const scopeRef = useRef({ notebookId, noteId })
  scopeRef.current = { notebookId, noteId }
  const onResolvedTitleRef = useRef(onResolvedTitle)
  onResolvedTitleRef.current = onResolvedTitle

  useEffect(() => {
    if (!notebookId || !noteId) {
      setState({
        notebookId,
        noteId,
        note: null,
        loading: false,
        error: "未指定笔记。",
      })
      return
    }

    const controller = new AbortController()
    const targetNb = notebookId
    const targetNote = noteId

    setState((prev) => ({
      notebookId: targetNb,
      noteId: targetNote,
      note:
        prev.notebookId === targetNb && prev.noteId === targetNote
          ? prev.note
          : null,
      loading: true,
      error: null,
    }))

    getNote(targetNb, targetNote, controller.signal)
      .then((note) => {
        if (
          controller.signal.aborted ||
          scopeRef.current.notebookId !== targetNb ||
          scopeRef.current.noteId !== targetNote
        ) {
          return
        }
        if (note.notebook_id !== targetNb || note.id !== targetNote) {
          setState({
            notebookId: targetNb,
            noteId: targetNote,
            note: null,
            loading: false,
            error: "笔记与当前课程不匹配。",
          })
          return
        }
        setState({
          notebookId: targetNb,
          noteId: targetNote,
          note,
          loading: false,
          error: null,
        })
        if (note.title) {
          onResolvedTitleRef.current?.(note.title)
        }
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          isAbortError(error) ||
          scopeRef.current.notebookId !== targetNb ||
          scopeRef.current.noteId !== targetNote
        ) {
          return
        }
        setState({
          notebookId: targetNb,
          noteId: targetNote,
          note: null,
          loading: false,
          error: formatErrorMessage(error, "读取保存笔记失败，请重试。"),
        })
      })

    return () => controller.abort()
  }, [notebookId, noteId, attempt])

  const effective =
    state.notebookId === notebookId && state.noteId === noteId
      ? state
      : {
          notebookId,
          noteId,
          note: null,
          loading: true,
          error: null,
        }

  const displayTitle = effective.note?.title ?? initialTitle

  return (
    <section
      className="sn-journal sn-journal-thread-only sn-split-readonly-note"
      aria-label={`只读笔记：${displayTitle}`}
      data-readonly-note-id={noteId}
    >
      <div className="sn-journal-toolbar">
        <div className="sn-journal-toolbar-group">
          <span className="sn-split-readonly-tag">只读对照</span>
          {effective.note && (
            <span className="sn-journal-status sn-mono">
              更新于 {formatTimestamp(effective.note.updated_at)}
            </span>
          )}
        </div>

        <div className="sn-journal-toolbar-group">
          <button
            type="button"
            className="sn-journal-btn"
            disabled={effective.loading}
            onClick={() => setAttempt((count) => count + 1)}
          >
            <IconRefresh size={13} />
            <span>刷新</span>
          </button>
        </div>
      </div>

      <div className="sn-split-readonly-scroll">
        {effective.loading && !effective.note ? (
          <HotPreview course={notebookId} resource={"notes/"+noteId}><div className="sn-journal-empty" role="status">
            <p>正在读取笔记内容…</p>
          </div></HotPreview>
        ) : effective.error && !effective.note ? (
          <div className="sn-journal-empty">
            <div className="sn-journal-alert" role="alert">
              <span>{effective.error}</span>
              <button
                type="button"
                className="sn-journal-btn"
                onClick={() => setAttempt((count) => count + 1)}
              >
                重试
              </button>
            </div>
          </div>
        ) : effective.note ? (
          <article className="sn-split-readonly-article">
            <h2 className="sn-split-readonly-title">{effective.note.title}</h2>
            {effective.note.markdown ? (
              <div className="sn-journal-preview sn-split-readonly-body">
                <RichMarkdownDocument
                  content={effective.note.markdown}
                  documentKey={`split-note:${effective.note.id}`}
                  className="sn-journal-note-markdown"
                  allowLocalNoteImages
                />
              </div>
            ) : (
              <p className="sn-journal-status">空白正文</p>
            )}
          </article>
        ) : null}
      </div>
    </section>
  )
}
