import { Choice } from "./../../Choice"
import { WorkspaceImage } from "../../../cloud/Media"
import { useNoteCreation } from "../useNoteCreation"
import { dispatchNotesUpdated } from "../noteEvents"
import { useEffect, useMemo, useRef, useState } from "react"
import { dispatchSourcesUpdated } from "../../sources/sourceCache"
import { JournalApiError, formatErrorMessage, listNotes, saveChatTurnToNote, saveChatTurnsToNote, updateNote } from "../api"
import type { ChatAttachmentMeta, CitationSnapshot, Note } from "../types"

export interface SaveToNoteTurnItem {
  markdown: string
  userQuestion?: string | null
  attachments?: readonly ChatAttachmentMeta[]
  webMessageId?: string
  citations?: readonly CitationSnapshot[]
}

export { NOTES_UPDATED_EVENT } from "../noteEvents"

export function notifyNotesUpdated(notebookId: string) {
  dispatchNotesUpdated(notebookId)
  dispatchSourcesUpdated(notebookId)
}

export interface SaveToNoteDialogProps {
  notebookId: string
  initialTitle: string
  markdown: string
  userQuestion?: string | null
  attachments?: readonly ChatAttachmentMeta[]
  webMessageId?: string
  citations?: readonly CitationSnapshot[]
  turns?: readonly SaveToNoteTurnItem[]
  onClose: () => void
  onSaved?: (note: Note, mode: "create" | "append", meta?: { copiedImages?: number; archivedSources?: number }) => void
}

const SHORT_DOC_CHAR_THRESHOLD = 1500

export function SaveToNoteDialog({
  notebookId,
  initialTitle,
  markdown,
  userQuestion = null,
  attachments = [],
  citations = [],
  webMessageId,
  turns,
  onClose,
  onSaved,
}: SaveToNoteDialogProps) {
  const [notes, setNotes] = useState<Note[]>([])
  const [loading, setLoading] = useState(true)
  const [mode, setMode] = useState<"create" | "append">("create")
  const [targetNoteId, setTargetNoteId] = useState("")
  const [title, setTitle] = useState(initialTitle)
  const multiTurns = turns && turns.length > 0 ? turns : null
  const isMultiTurn = Boolean(multiTurns && multiTurns.length > 1)
  const allAttachments = useMemo(
    () =>
      multiTurns
        ? multiTurns.flatMap((t) => (t.attachments ? [...t.attachments] : []))
        : [...attachments],
    [attachments, multiTurns],
  )
  const allQuestions = useMemo(
    () =>
      multiTurns
        ? multiTurns.map((t) => (t.userQuestion ?? "").trim()).filter(Boolean)
        : [(userQuestion ?? "").trim()].filter(Boolean),
    [multiTurns, userQuestion],
  )
  const cleanQuestion = (userQuestion ?? "").trim()
  const imageAttachments = useMemo(
    () => allAttachments.filter((a) => a.kind === "image"),
    [allAttachments],
  )
  const shortDocAttachments = useMemo(
    () =>
      allAttachments.filter(
        (a) =>
          a.kind === "document" &&
          (a.extracted_chars ?? 0) > 0 &&
          (a.extracted_chars ?? 0) <= SHORT_DOC_CHAR_THRESHOLD,
      ),
    [allAttachments],
  )
  const longDocAttachments = useMemo(
    () =>
      allAttachments.filter(
        (a) =>
          a.kind === "document" &&
          ((a.extracted_chars ?? 0) === 0 || (a.extracted_chars ?? 0) > SHORT_DOC_CHAR_THRESHOLD),
      ),
    [allAttachments],
  )
  const isChatTurnContext = Boolean(
    multiTurns || webMessageId || cleanQuestion || attachments.length > 0 || citations.length > 0,
  )
  const [includeQuestion, setIncludeQuestion] = useState(allQuestions.length > 0)
  const [includeImages, setIncludeImages] = useState(imageAttachments.length > 0)
  const [archiveLongDocs, setArchiveLongDocs] = useState(false)
  const [includeToc, setIncludeToc] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const { createNote } = useNoteCreation()
  const inFlight = useRef(false)
  const dialogRef = useRef<HTMLDialogElement>(null)
  const submitRef = useRef<HTMLButtonElement>(null)
  const attempt = useRef<{ options: string; id: string } | null>(null)
  const closeRef = useRef<HTMLButtonElement>(null)

  const previewMarkdown = useMemo(() => {
    if (multiTurns && multiTurns.length > 1) {
      const blocks: string[] = []
      if (includeToc) {
        const toc = multiTurns.map(
          (t, idx) => `- 第 ${idx + 1} 轮：${(t.userQuestion ?? "").trim().slice(0, 48) || `问答 ${idx + 1}`}`,
        )
        blocks.push(`## 问答目录\n\n${toc.join("\n")}`)
      }
      multiTurns.forEach((t, idx) => {
        const sub: string[] = []
        const q = (t.userQuestion ?? "").trim()
        if (includeQuestion && q) {
          sub.push(q.length <= 80 && !q.includes("\n") ? `## 第 ${idx + 1} 轮 · 问：${q}` : `## 第 ${idx + 1} 轮 · 提问\n\n${q}`)
        } else {
          sub.push(`## 第 ${idx + 1} 轮`)
        }
        const imgs = (t.attachments ?? []).filter((a) => a.kind === "image")
        if (includeImages && imgs.length > 0) {
          sub.push(imgs.map((img) => `![${img.filename}](本地笔记图片)`).join("\n"))
        }
        sub.push(includeQuestion && q ? `### 解答与笔记\n\n${t.markdown}` : t.markdown)
        blocks.push(sub.join("\n\n"))
      })
      return blocks.join("\n\n---\n\n")
    }
    const parts: string[] = []
    if (includeQuestion && cleanQuestion) {
      parts.push(
        cleanQuestion.includes("\n") || cleanQuestion.length > 90
          ? `## 问：\n\n${cleanQuestion}`
          : `## 问：${cleanQuestion}`,
      )
    }
    if (includeImages && imageAttachments.length > 0) {
      parts.push(imageAttachments.map((img) => `![${img.filename}](本地笔记图片)`).join("\n"))
    }
    if (shortDocAttachments.length > 0) {
      parts.push(shortDocAttachments.map((d) => `**附件：${d.filename}**（短文本自动嵌入正文）`).join("\n"))
    }
    if (longDocAttachments.length > 0) {
      parts.push(
        longDocAttachments
          .map((d) =>
            archiveLongDocs || d.saved_source_id
              ? `> 📎 附件资料：${d.filename}（归档至补充资料并生成可跳转链接）`
              : `> 📎 临时附件：${d.filename}（自动附前 300 字摘要）`,
          )
          .join("\n"),
      )
    }
    parts.push(includeQuestion && cleanQuestion ? `### 解答与笔记\n\n${markdown}` : markdown)
    return parts.join("\n\n")
  }, [
    archiveLongDocs,
    cleanQuestion,
    imageAttachments,
    includeImages,
    includeQuestion,
    includeToc,
    longDocAttachments,
    markdown,
    multiTurns,
    shortDocAttachments,
  ])

  useEffect(() => {
    const trigger = document.activeElement
    const dialog = dialogRef.current
    dialog?.showModal()
    dialog?.querySelector("input")?.focus()
    return () => {
      dialog?.close()
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus()
    }
  }, [])

  useEffect(() => {
    if (saving) dialogRef.current?.focus()
    else if (saved) closeRef.current?.focus()
    else if (error) {
      if (mode === "create" && !attempt.current) dialogRef.current?.querySelector("input")?.focus()
      else submitRef.current?.focus()
    }
  }, [saving, saved, error])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    listNotes(notebookId, controller.signal)
      .then((items) => {
        if (controller.signal.aborted) return
        setNotes(items)
        if (items.length > 0) {
          setTargetNoteId(items[0].id)
        }
        setLoading(false)
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [notebookId])

  async function handleConfirm() {
    if (inFlight.current || saved) return
    inFlight.current = true
    setSaving(true)
    setError(null)
    try {
      // The answer is fixed for this dialog. Only repeat an unchanged submission.
      const options = JSON.stringify([notebookId, mode, mode === "create" ? title.trim() : targetNoteId,
        includeQuestion, includeImages, archiveLongDocs, includeToc])
      if (attempt.current?.options !== options) attempt.current = { options, id: crypto.randomUUID() }
      const request_id = attempt.current.id
      const attachmentIds = (items: readonly ChatAttachmentMeta[]) =>
        items.filter((a) => includeImages || a.kind !== "image").map((a) => a.id)
      if (multiTurns && multiTurns.length > 1) {
        if (mode === "append" && !targetNoteId) {
          throw new Error("请选择要追加的目标笔记。")
        }
        const res = await saveChatTurnsToNote(notebookId, {
          mode,
          request_id,
          ...(mode === "create"
            ? { title: title.trim() || `${initialTitle || "多轮问答笔记"}` }
            : { target_note_id: targetNoteId }),
          include_question: includeQuestion,
          include_images: includeImages,
          archive_long_docs: archiveLongDocs,
          include_toc: includeToc,
          turns: multiTurns.map((t) => ({
            answer_markdown: t.markdown,
            web_message_id: t.webMessageId,
            user_question: (t.userQuestion ?? "").trim() || undefined,
            attachment_ids: attachmentIds(t.attachments ?? []),
            citations: (t.citations ?? []).map((c) => ({
              source_id: c.source_id,
              filename: c.filename,
              locator: c.locator as unknown as Record<string, unknown>,
            })),
          })),
        })
        notifyNotesUpdated(notebookId)
        onSaved?.(res.note, mode, {
          copiedImages: res.copied_images,
          archivedSources: res.archived_sources,
        })
      } else if (isChatTurnContext) {
        if (mode === "append" && !targetNoteId) {
          throw new Error("请选择要追加的目标笔记。")
        }
        const res = await saveChatTurnToNote(notebookId, {
          mode,
          request_id,
          ...(mode === "create"
            ? { title: title.trim() || (cleanQuestion.slice(0, 36) || "课程问答笔记") }
            : { target_note_id: targetNoteId }),
          answer_markdown: markdown,
          web_message_id: webMessageId,
          user_question: cleanQuestion || undefined,
          include_question: includeQuestion,
          include_images: includeImages,
          archive_long_docs: archiveLongDocs,
          attachment_ids: attachmentIds(attachments),
          citations: citations.map((c) => ({
            source_id: c.source_id,
            filename: c.filename,
            locator: c.locator as unknown as Record<string, unknown>,
          })),
        })
        notifyNotesUpdated(notebookId)
        onSaved?.(res.note, mode, {
          copiedImages: res.copied_images,
          archivedSources: res.archived_sources,
        })
      } else if (mode === "create") {
        const cleanTitle = title.trim() || "课程问答笔记"
        const created = await createNote(notebookId, {
          title: cleanTitle,
          markdown,
        })
        notifyNotesUpdated(notebookId)
        onSaved?.(created, "create")
      } else {
        if (!targetNoteId) throw new Error("请选择要追加的目标笔记。")
        const updated = await updateNote(notebookId, targetNoteId, { append_markdown: markdown, request_id })
        notifyNotesUpdated(notebookId)
        onSaved?.(updated, "append")
      }
      setSaved(true)
    } catch (err) {
      if (err instanceof JournalApiError && (err.status === 410 ||
          (mode === "append" && err.status === 404 && err.code === "not_found"))) {
        // Never silently redirect an append into another existing note.
        setNotes(items => items.filter(item => item.id !== targetNoteId))
        setTargetNoteId("")
        setMode("create")
        attempt.current = null
        setError("目标笔记已删除。本次未写入，请确认新建笔记或重新选择追加目标。")
      } else {
        setError(formatErrorMessage(err, "保存到笔记失败，请重试。"))
      }
    } finally {
      inFlight.current = false
      setSaving(false)
    }
  }

  return (
    <dialog
      className="sn-rich-lightbox sn-save-note-modal"
      onCancel={event => event.preventDefault()}
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-label="保存到本课程笔记"
      onMouseDown={(event) => { if (event.target === event.currentTarget) event.preventDefault() }}
      onKeyDown={(e) => {
        e.stopPropagation()
        if (saving && e.key === "Tab") {
          e.preventDefault()
          return
        }
        if (e.key !== "Tab") return
        const focusable = e.currentTarget.querySelectorAll<HTMLElement>(
          "button:not(:disabled), input:not(:disabled), select:not(:disabled)",
        )
        const first = focusable[0]
        const last = focusable[focusable.length - 1]
        if (e.shiftKey && (e.target === first || e.target === e.currentTarget)) {
          e.preventDefault()
          last?.focus()
        } else if (!e.shiftKey && e.target === last) {
          e.preventDefault()
          first?.focus()
        }
      }}
    >
      <div className="sn-save-note-dialog">
        <div className="sn-save-note-head">
          <strong>
            {isMultiTurn ? `保存 ${multiTurns!.length} 轮问答到本课程笔记` : "保存到本课程笔记"}
          </strong>
          <button
            ref={closeRef}
            type="button"
            className="sn-journal-chip-remove"
            aria-label="关闭对话框"
            disabled={saving}
            onClick={onClose}
          >
            ×
          </button>
        </div>

        <div className="sn-journal-mode-group" role="radiogroup" aria-label="保存方式">
          <button
            type="button"
            role="radio"
            aria-checked={mode === "create"}
            disabled={saving || saved}
            className={`sn-journal-mode-btn${mode === "create" ? " is-active" : ""}`}
            onClick={() => setMode("create")}
          >
            新建笔记
          </button>
          <button
            type="button"
            role="radio"
            aria-checked={mode === "append"}
            disabled={saving || saved || notes.length === 0}
            className={`sn-journal-mode-btn${mode === "append" ? " is-active" : ""}`}
            onClick={() => {
              if (!targetNoteId) setTargetNoteId(notes[0]?.id ?? "")
              setMode("append")
              setError(null)
            }}
          >
            追加到已有笔记
          </button>
        </div>

        {mode === "create" ? (
          <label className="sn-journal-field">
            <span className="sn-journal-label">新笔记标题</span>
            <input
              type="text"
              className="sn-journal-input"
              value={title}
              maxLength={120}
              disabled={saving || saved}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
        ) : (
          <label className="sn-journal-field">
            <span className="sn-journal-label">选择本课程笔记</span>
            <Choice
              className="sn-journal-input"
              disabled={saving || saved || loading || notes.length === 0}
              value={targetNoteId}
              onChange={(e) => setTargetNoteId(e.target.value)}
            >
              {notes.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.title}
                </option>
              ))}
            </Choice>
          </label>
        )}

        {isChatTurnContext && (
          <div className="sn-save-note-options">
            {allQuestions.length > 0 && (
              <label className="sn-save-note-check">
                <input
                  type="checkbox"
                  checked={includeQuestion}
                  disabled={saving || saved}
                  onChange={(e) => setIncludeQuestion(e.target.checked)}
                />
                <span>
                  {isMultiTurn
                    ? `包含每轮提问（成对收录全部 ${multiTurns!.length} 轮「问 + 答」）`
                    : "包含本轮提问（成对收录「问 + 答」）"}
                </span>
              </label>
            )}
            {isMultiTurn && (
              <label className="sn-save-note-check">
                <input
                  type="checkbox"
                  checked={includeToc}
                  disabled={saving || saved}
                  onChange={(e) => setIncludeToc(e.target.checked)}
                />
                <span>在笔记顶部生成问答目录</span>
              </label>
            )}
            {imageAttachments.length > 0 && (
              <div className="sn-save-note-img-opt">
                <label className="sn-save-note-check">
                  <input
                    type="checkbox"
                    checked={includeImages}
                    disabled={saving || saved}
                    onChange={(e) => setIncludeImages(e.target.checked)}
                  />
                  <span>
                    保留{isMultiTurn ? "所选轮次" : "本轮"}图片（{imageAttachments.length} 张 · 独立存储，删对话不丢失）
                  </span>
                </label>
                {includeImages && (
                  <div className="sn-save-note-thumbs">
                    {imageAttachments.slice(0, 6).map((img) =>
                      img.preview_url ? (
                        <WorkspaceImage
                          key={img.id}
                          src={img.preview_url}
                          alt={img.filename}
                          className="sn-save-note-thumb"
                        />
                      ) : null,
                    )}
                  </div>
                )}
              </div>
            )}
            {shortDocAttachments.length > 0 && (
              <p className="sn-save-note-hint">
                短文本/代码附件（{shortDocAttachments.length} 份，≤1500 字）将自动嵌入笔记正文。
              </p>
            )}
            {longDocAttachments.length > 0 && (
              <label className="sn-save-note-check">
                <input
                  type="checkbox"
                  checked={archiveLongDocs}
                  disabled={saving || saved}
                  onChange={(e) => setArchiveLongDocs(e.target.checked)}
                />
                <span>
                  同时将较长临时文档归档至本课「补充资料」（{longDocAttachments.length} 份，不勾选则仅记摘要）
                </span>
              </label>
            )}
          </div>
        )}

        {(webMessageId || multiTurns?.some(t => t.webMessageId)) &&
          <small>保存时会在对应回答后附上网页参考链接。</small>}
        <div className="sn-save-note-preview">
          <span className="sn-journal-label">将保存的 Markdown 内容（{previewMarkdown.length} 字）</span>
          <pre className="sn-context-summary-pre">
            {previewMarkdown.slice(0, 600)}
            {previewMarkdown.length > 600 ? "\n…" : ""}
          </pre>
        </div>

        {error && (
          <div className="sn-journal-alert" role="alert">
            <span>{error}</span>
          </div>
        )}

        <div className="sn-save-note-footer">
          {saved && <span role="status">已保存</span>}
          <button
            type="button"
            ref={submitRef}
            className="sn-journal-btn sn-journal-btn-primary"
            disabled={saving || saved}
            onClick={() => void handleConfirm()}
          >
            {saving ? "保存中…" : "确认保存"}
          </button>
        </div>
      </div>
    </dialog>
  )
}
