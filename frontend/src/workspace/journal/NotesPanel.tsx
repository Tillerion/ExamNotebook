import { useNoteCreation } from "./useNoteCreation"
import { lazy, Suspense, useEffect, useId, useRef, useState } from "react"
import {
  buildNotePatch,
  formatErrorMessage,
  formatTimestamp,
  isAbortError,
  JournalApiError,
  listNotes,
  MAX_TITLE_LENGTH,
  sortByUpdatedDesc,
  updateNote,
  validateNoteMarkdown,
  validateTitle,
} from "./api"
import { RichMarkdownDocument } from "./v4/RichMarkdownDocument"
import { NOTES_UPDATED_EVENT } from "./noteEvents"
import { dispatchSourcesUpdated } from "../sources/sourceCache"
import type { Note, NotesPanelProps } from "./types"
import "./journal.css"

const MarkdownEditor = lazy(() => import("../markdown/MarkdownEditor"))

interface NotesState {
  notebookId: string
  notes: Note[]
  loading: boolean
  loadError: string | null
  mode: "view" | "create"
  selectedNoteId: string | null
  draftTitle: string
  draftMarkdown: string
  editorView: "edit" | "preview"
  saving: boolean
  conflict: boolean
  draftBase: Note | null
  saveError: string | null
  saveNotice: string | null
}

function createInitialNotesState(notebookId: string): NotesState {
  return {
    notebookId,
    notes: [],
    loading: Boolean(notebookId),
    loadError: null,
    mode: "view",
    selectedNoteId: null,
    draftTitle: "",
    draftMarkdown: "",
    editorView: "edit",
    saving: false,
    conflict: false,
    draftBase: null,
    saveError: null,
    saveNotice: null,
  }
}

export function NotesPanel({
  notebookId,
  hideRailTitle = false,
  selectedNoteId: externalSelectedNoteId = null,
  onNoteSaved,
  onDirtyChange,
  onOpenSource,
}: NotesPanelProps) {
  const [state, setState] = useState<NotesState>(() =>
    createInitialNotesState(notebookId),
  )
  const [loadAttempt, setLoadAttempt] = useState(0)

  const activeNotebookRef = useRef(notebookId)
  activeNotebookRef.current = notebookId
  const onNoteSavedRef = useRef(onNoteSaved)
  onNoteSavedRef.current = onNoteSaved
  const onDirtyChangeRef = useRef(onDirtyChange)
  onDirtyChangeRef.current = onDirtyChange

  useEffect(() => {
    if (!externalSelectedNoteId) return
    const active = state.draftBase ?? state.notes.find((note) => note.id === state.selectedNoteId)
    const unsaved = state.mode === "create" ? state.draftTitle || state.draftMarkdown
      : active && buildNotePatch(active, state.draftTitle, state.draftMarkdown)
    if (externalSelectedNoteId !== state.selectedNoteId && unsaved &&
      !window.confirm("笔记有未保存的改动，确定切换笔记？")) return
    setState((prev) => {
      if (prev.notebookId !== notebookId || prev.saving) return prev
      const match = prev.notes.find((n) => n.id === externalSelectedNoteId)
      if (!match || (prev.mode === "view" && prev.selectedNoteId === match.id)) return prev
      return {
        ...prev,
        mode: "view",
        conflict: false,
        draftBase: null,
        selectedNoteId: match.id,
        draftTitle: match.title,
        draftMarkdown: match.markdown,
        saveError: null,
        saveNotice: null,
      }
    })
  }, [externalSelectedNoteId, notebookId])

  const { createNote, resetCreation } = useNoteCreation()
  const mutationAbortRef = useRef<AbortController | null>(null)
  const titleInputId = useId()

  useEffect(() => {
    const handler = (event: Event) => {
      const detail = (event as CustomEvent<{ notebookId?: string }>).detail
      if (!detail?.notebookId || detail.notebookId === activeNotebookRef.current) {
        setLoadAttempt((count) => count + 1)
      }
    }
    window.addEventListener(NOTES_UPDATED_EVENT, handler)
    return () => {
      window.removeEventListener(NOTES_UPDATED_EVENT, handler)
      mutationAbortRef.current?.abort()
      mutationAbortRef.current = null
    }
  }, [])

  useEffect(() => {
    activeNotebookRef.current = notebookId

    if (!notebookId) {
      setState(createInitialNotesState(""))
      return
    }

    const controller = new AbortController()
    const targetNotebookId = notebookId

    setState((prev) => {
      if (prev.notebookId !== targetNotebookId) {
        return createInitialNotesState(targetNotebookId)
      }
      return {
        ...prev,
        loading: true,
        loadError: null,
      }
    })

    listNotes(targetNotebookId, controller.signal)
      .then((items) => {
        if (
          controller.signal.aborted ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return
        }
        const scoped = sortByUpdatedDesc(
          items.filter((item) => item.notebook_id === targetNotebookId),
        )
        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            activeNotebookRef.current !== targetNotebookId
          ) {
            return prev
          }
          const externalMatch = externalSelectedNoteId
            ? scoped.find((item) => item.id === externalSelectedNoteId) ?? null
            : null
          const preserved =
            prev.mode === "view" && prev.selectedNoteId
              ? scoped.find((item) => item.id === prev.selectedNoteId) ?? null
              : null
          const nextSelected = preserved ?? externalMatch ?? scoped[0] ?? null
          // A list refresh (e.g. saving an answer from chat) must not
          // silently rebase a dirty draft onto a newer server revision.
          const original = prev.draftBase ?? prev.notes.find((item) => item.id === prev.selectedNoteId)
          if (prev.mode === "create" || prev.saving) {
            return { ...prev, notes: prev.saving ? prev.notes : scoped, loading: false, loadError: null }
          }
          if (original && buildNotePatch(original, prev.draftTitle, prev.draftMarkdown)) {
            if (!preserved) {
              return {
                ...prev, notes: scoped, loading: false, loadError: null,
                mode: "create", selectedNoteId: null, draftBase: null, conflict: true, saveNotice: null,
                saveError: "原笔记已删除，请另存为新笔记保留草稿。",
              }
            }
            return { ...prev, notes: scoped, draftBase: original, loading: false, loadError: null }
          }
          return {
            ...prev,
            notes: scoped,
            conflict: false,
            draftBase: null,
            loading: false,
            loadError: null,
            mode: "view",
            selectedNoteId: nextSelected ? nextSelected.id : null,
            draftTitle: nextSelected ? nextSelected.title : "",
            draftMarkdown: nextSelected ? nextSelected.markdown : "",
            saveError: null,
            saveNotice: preserved && preserved.updated_at === original?.updated_at ? prev.saveNotice : null,
          }
        })
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          isAbortError(error) ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return
        }
        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            activeNotebookRef.current !== targetNotebookId
          ) {
            return prev
          }
          return {
            ...prev,
            loading: false,
            loadError: formatErrorMessage(error, "读取笔记失败，请重试。"),
          }
        })
      })

    return () => {
      controller.abort()
    }
  }, [notebookId, loadAttempt])

  const effective =
    state.notebookId === notebookId ? state : createInitialNotesState(notebookId)

  const selectedNote =
    effective.mode === "view" && effective.selectedNoteId
      ? effective.draftBase ?? effective.notes.find(
          (item) =>
            item.id === effective.selectedNoteId &&
            item.notebook_id === notebookId,
        ) ?? null
      : null

  const pendingPatch = selectedNote
    ? buildNotePatch(selectedNote, effective.draftTitle, effective.draftMarkdown)
    : null
  const isDirty = effective.mode === "create"
    ? Boolean(effective.draftTitle || effective.draftMarkdown) : pendingPatch !== null

  useEffect(() => {
    onDirtyChangeRef.current?.(isDirty)
    if (!isDirty) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener("beforeunload", warn)
    return () => {
      window.removeEventListener("beforeunload", warn)
      onDirtyChangeRef.current?.(false)
    }
  }, [isDirty])

  function mayLeaveDraft() {
    return !isDirty || window.confirm("笔记有未保存的改动，确定离开当前笔记？")
  }

  function selectNote(note: Note) {
    if (note.notebook_id !== notebookId || state.notebookId !== notebookId) {
      return
    }
    if (note.id === selectedNote?.id || !mayLeaveDraft()) return
    setState((prev) => {
      if (prev.notebookId !== notebookId) return prev
      return {
        ...prev,
        mode: "view",
        conflict: false,
        draftBase: null,
        selectedNoteId: note.id,
        draftTitle: note.title,
        draftMarkdown: note.markdown,
        editorView: "edit",
        saveError: null,
        saveNotice: null,
      }
    })
  }

  function startCreate() {
    if (!notebookId || state.notebookId !== notebookId || !mayLeaveDraft()) return
    resetCreation()
    setState((prev) => {
      if (prev.notebookId !== notebookId) return prev
      return {
        ...prev,
        mode: "create",
        conflict: false,
        draftBase: null,
        draftTitle: "",
        draftMarkdown: "",
        editorView: "edit",
        saveError: null,
        saveNotice: null,
      }
    })
  }

  function cancelCreate() {
    if (state.notebookId !== notebookId || !mayLeaveDraft()) return
    setState((prev) => {
      if (prev.notebookId !== notebookId) return prev
      const fallback =
        (prev.selectedNoteId
          ? prev.notes.find((item) => item.id === prev.selectedNoteId)
          : null) ??
        prev.notes[0] ??
        null
      return {
        ...prev,
        mode: "view",
        conflict: false,
        draftBase: null,
        selectedNoteId: fallback ? fallback.id : null,
        draftTitle: fallback ? fallback.title : "",
        draftMarkdown: fallback ? fallback.markdown : "",
        editorView: "edit",
        saveError: null,
        saveNotice: null,
      }
    })
  }

  async function handleSave(asCopy = false) {
    if (
      !notebookId ||
      state.notebookId !== notebookId ||
      activeNotebookRef.current !== notebookId ||
      effective.saving
    ) {
      return
    }

    if (effective.conflict && !asCopy) {
      setState((prev) => ({ ...prev, saveError: "未覆盖原笔记，请点击「另存为新笔记」保留当前草稿。" }))
      return
    }
    const titleCheck = validateTitle(effective.draftTitle)
    if (!titleCheck.ok) {
      setState((prev) =>
        prev.notebookId === notebookId
          ? { ...prev, saveError: titleCheck.message, saveNotice: null }
          : prev,
      )
      return
    }

    const bodyCheck = validateNoteMarkdown(effective.draftMarkdown)
    if (!bodyCheck.ok) {
      setState((prev) =>
        prev.notebookId === notebookId
          ? { ...prev, saveError: bodyCheck.message, saveNotice: null }
          : prev,
      )
      return
    }

    const targetNotebookId = notebookId

    if (effective.mode === "create" || asCopy) {
      mutationAbortRef.current?.abort()
      const controller = new AbortController()
      mutationAbortRef.current = controller

      setState((prev) =>
        prev.notebookId === targetNotebookId
          ? { ...prev, saving: true, saveError: null, saveNotice: null }
          : prev,
      )

      try {
        const created = await createNote(
          targetNotebookId,
          {
            title: asCopy && titleCheck.value.length <= MAX_TITLE_LENGTH - 4
              ? titleCheck.value + "（副本）" : titleCheck.value,
            markdown: effective.draftMarkdown,
          },
          controller.signal,
        )

        if (
          controller.signal.aborted ||
          activeNotebookRef.current !== targetNotebookId ||
          created.notebook_id !== targetNotebookId
        ) {
          return
        }

        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            activeNotebookRef.current !== targetNotebookId
          ) {
            return prev
          }
          const nextNotes = sortByUpdatedDesc([
            created,
            ...prev.notes.filter((item) => item.id !== created.id),
          ])
          return {
            ...prev,
            notes: nextNotes,
            mode: "view",
            selectedNoteId: created.id,
            conflict: false,
            draftBase: null,
            draftTitle: created.title,
            draftMarkdown: created.markdown,
            saving: false,
            saveError: null,
            saveNotice: "已保存并同步至来源「笔记」文件夹",
          }
        })
        if (asCopy) setLoadAttempt((count) => count + 1)
        onNoteSavedRef.current?.()
        dispatchSourcesUpdated(targetNotebookId)
      } catch (error: unknown) {
        if (
          controller.signal.aborted ||
          isAbortError(error) ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return
        }
        setState((prev) =>
          prev.notebookId === targetNotebookId
            ? {
                ...prev,
                saving: false,
                saveError: formatErrorMessage(error, "创建笔记失败，请重试。"),
              }
            : prev,
        )
      } finally {
        if (mutationAbortRef.current === controller) {
          mutationAbortRef.current = null
        }
      }
      return
    }

    if (!selectedNote || selectedNote.notebook_id !== targetNotebookId) {
      return
    }

    const patch = buildNotePatch(
      selectedNote,
      effective.draftTitle,
      effective.draftMarkdown,
    )
    if (patch === null) {
      return
    }

    mutationAbortRef.current?.abort()
    const controller = new AbortController()
    mutationAbortRef.current = controller
    const targetNoteId = selectedNote.id

    setState((prev) =>
      prev.notebookId === targetNotebookId
        ? { ...prev, saving: true, saveError: null, saveNotice: null }
        : prev,
    )

    try {
      const updated = await updateNote(
        targetNotebookId,
        targetNoteId,
        { ...patch, expected_updated_at: selectedNote.updated_at },
        controller.signal,
      )

      if (
        controller.signal.aborted ||
        activeNotebookRef.current !== targetNotebookId ||
        updated.notebook_id !== targetNotebookId
      ) {
        return
      }

      setState((prev) => {
        if (
          prev.notebookId !== targetNotebookId ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return prev
        }
        const nextNotes = sortByUpdatedDesc(
          prev.notes.map((item) => (item.id === updated.id ? updated : item)),
        )
        const stillEditingUpdated =
          prev.mode === "view" && prev.selectedNoteId === updated.id
        return {
          ...prev,
          notes: nextNotes,
          draftBase: null,
          draftTitle: stillEditingUpdated ? updated.title : prev.draftTitle,
          draftMarkdown: stillEditingUpdated
            ? updated.markdown
            : prev.draftMarkdown,
          saving: false,
          saveError: null,
          saveNotice: stillEditingUpdated
            ? "已保存并同步至来源「笔记」文件夹"
            : prev.saveNotice,
        }
      })
      onNoteSavedRef.current?.()
      dispatchSourcesUpdated(targetNotebookId)
    } catch (error: unknown) {
      if (
        controller.signal.aborted ||
        isAbortError(error) ||
        activeNotebookRef.current !== targetNotebookId
      ) {
        return
      }
      const deleted = error instanceof JournalApiError && error.status === 404 && error.code === "not_found"
      const conflict = deleted || (error instanceof JournalApiError && error.code === "note_conflict")
      setState((prev) =>
        prev.notebookId === targetNotebookId
          ? {
              ...prev,
              saving: false,
              conflict,
              saveError: deleted
                ? "原笔记已删除，请另存为新笔记保留草稿。"
                : formatErrorMessage(error, "保存笔记失败，请重试。"),
            }
          : prev,
      )
      if (conflict) setLoadAttempt((count) => count + 1)
    } finally {
      if (mutationAbortRef.current === controller) {
        mutationAbortRef.current = null
      }
    }
  }

  function handleEditorKeyDown(event: React.KeyboardEvent<HTMLElement>) {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault()
      if (effective.mode === "create" || isDirty) {
        void handleSave()
      }
    }
  }

  const showEditor = effective.mode === "create" || selectedNote !== null

  return (
    <section className="sn-journal sn-notes-panel" aria-label="课程笔记">
      <aside className="sn-journal-rail" aria-label="笔记列表">
        <div
          className={`sn-journal-rail-header${hideRailTitle ? " sn-journal-rail-header-compact" : ""}`}
        >
          {!hideRailTitle && <h2 className="sn-journal-heading">笔记</h2>}
          <button
            type="button"
            className="sn-journal-btn sn-journal-btn-primary"
            disabled={!notebookId || effective.loading || effective.saving}
            onClick={startCreate}
          >
            新建笔记
          </button>
        </div>

        <div className="sn-journal-list-wrap">
          {effective.loading ? (
            <div className="sn-journal-rail-state" role="status">
              <p>正在加载笔记…</p>
            </div>
          ) : effective.loadError ? (
            <div className="sn-journal-rail-state">
              <div className="sn-journal-alert" role="alert">
                <span>{effective.loadError}</span>
                <button
                  type="button"
                  className="sn-journal-btn"
                  onClick={() => setLoadAttempt((count) => count + 1)}
                >
                  重试
                </button>
              </div>
            </div>
          ) : effective.notes.length === 0 ? (
            <div className="sn-journal-rail-state">
              <p>暂无笔记</p>
            </div>
          ) : (
            <ul className="sn-journal-list">
              {effective.notes.map((note) => {
                const isSelected =
                  effective.mode === "view" &&
                  effective.selectedNoteId === note.id
                return (
                  <li key={note.id}>
                    <button
                      type="button"
                      className="sn-journal-item-btn"
                      aria-current={isSelected ? "true" : undefined}
                      disabled={effective.saving}
                      onClick={() => selectNote(note)}
                    >
                      <span className="sn-journal-item-title">{note.title}</span>
                      <span className="sn-journal-item-meta">
                        {formatTimestamp(note.updated_at)}
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </aside>

      <div className="sn-journal-main">
        {!notebookId ? (
          <div className="sn-journal-empty">
            <p>未选择课程</p>
          </div>
        ) : showEditor ? (
          <>
            <div className="sn-journal-toolbar">
              <div className="sn-journal-toolbar-group">
                <div className="sn-journal-tabs" role="group" aria-label="笔记视图">
                  <button
                    type="button"
                    className="sn-journal-tab"
                    aria-pressed={effective.editorView === "edit"}
                    onClick={() =>
                      setState((prev) =>
                        prev.notebookId === notebookId
                          ? { ...prev, editorView: "edit" }
                          : prev,
                      )
                    }
                  >
                    编辑
                  </button>
                  <button
                    type="button"
                    className="sn-journal-tab"
                    aria-pressed={effective.editorView === "preview"}
                    onClick={() =>
                      setState((prev) =>
                        prev.notebookId === notebookId
                          ? { ...prev, editorView: "preview" }
                          : prev,
                      )
                    }
                  >
                    预览
                  </button>
                </div>

                {effective.saving ? (
                  <span className="sn-journal-status" role="status">
                    保存中…
                  </span>
                ) : effective.mode === "view" && isDirty ? (
                  <span className="sn-journal-status" role="status">
                    未保存
                  </span>
                ) : effective.saveNotice ? (
                  <span className="sn-journal-status" role="status">
                    {effective.saveNotice}
                  </span>
                ) : selectedNote ? (
                  <span className="sn-journal-status">
                    {formatTimestamp(selectedNote.updated_at)}
                  </span>
                ) : null}
              </div>

              <div className="sn-journal-toolbar-group">
                {effective.mode === "create" && (
                  <button
                    type="button"
                    className="sn-journal-btn"
                    disabled={effective.saving}
                    onClick={cancelCreate}
                  >
                    取消
                  </button>
                )}
                <button
                  type="button"
                  className="sn-journal-btn sn-journal-btn-primary"
                  disabled={
                    effective.saving || (effective.mode === "view" && !isDirty)
                  }
                  onClick={() => void handleSave(Boolean(effective.conflict))}
                >
                  {effective.conflict ? "另存为新笔记" : effective.mode === "create" ? "创建笔记" : "保存"}
                </button>
              </div>
            </div>

            <div className="sn-journal-editor" onKeyDown={handleEditorKeyDown}>
              {effective.saveError && (
                <div className="sn-journal-alert" role="alert">
                  <span>{effective.saveError}</span>
                </div>
              )}

              <div className="sn-journal-field">
                <label className="sn-journal-label" htmlFor={titleInputId}>
                  标题
                </label>
                <input
                  id={titleInputId}
                  type="text"
                  className="sn-journal-input sn-journal-title-input"
                  value={effective.draftTitle}
                  maxLength={MAX_TITLE_LENGTH}
                  placeholder="笔记标题"
                  disabled={effective.saving}
                  onChange={(event) => {
                    const value = event.target.value
                    setState((prev) =>
                      prev.notebookId === notebookId
                        ? {
                            ...prev,
                            draftTitle: value,
                            saveError: null,
                            saveNotice: null,
                          }
                        : prev,
                    )
                  }}
                />
              </div>

              <div className="sn-journal-field sn-journal-field-grow">
                <span className="sn-journal-label">正文</span>
                <div className="sn-note-live-editor" hidden={effective.editorView !== "edit"}>
                  <Suspense fallback={<div role="status">正在加载 Markdown 编辑器…</div>}>
                    <MarkdownEditor
                      key={`${notebookId}:${effective.mode === "create" ? "new" : selectedNote?.id}`}
                      testId="note-markdown-editor"
                      label="正文"
                      value={effective.draftMarkdown}
                      disabled={effective.saving}
                      onSaveShortcut={() => void handleSave()}
                      onChange={(value) => setState((prev) =>
                        prev.notebookId === notebookId
                          ? { ...prev, draftMarkdown: value, saveError: null, saveNotice: null }
                          : prev,
                      )}
                    />
                  </Suspense>
                </div>
                {effective.editorView === "preview" && (
                  <div
                    className="sn-journal-preview"
                    aria-label="笔记正文预览"
                  >
                    {effective.draftMarkdown ? (
                      <RichMarkdownDocument
                        content={effective.draftMarkdown}
                        documentKey={`note:${selectedNote?.id ?? "draft"}`}
                        className="sn-journal-note-markdown"
                        allowLocalNoteImages
                        onOpenSourceLink={onOpenSource}
                      />
                    ) : (
                      <span className="sn-journal-status">空白正文</span>
                    )}
                  </div>
                )}
              </div>
            </div>
          </>
        ) : effective.loading ? (
          <div className="sn-journal-empty" role="status">
            <p>正在加载笔记…</p>
          </div>
        ) : effective.loadError ? (
          <div className="sn-journal-empty">
            <div className="sn-journal-alert" role="alert">
              <span>{effective.loadError}</span>
              <button
                type="button"
                className="sn-journal-btn"
                onClick={() => setLoadAttempt((count) => count + 1)}
              >
                重试
              </button>
            </div>
          </div>
        ) : (
          <div className="sn-journal-empty">
            <p>暂无笔记</p>
            <button
              type="button"
              className="sn-journal-btn sn-journal-btn-primary"
              onClick={startCreate}
            >
              新建笔记
            </button>
          </div>
        )}
      </div>
    </section>
  )
}
