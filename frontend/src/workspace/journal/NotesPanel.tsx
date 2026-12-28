import { HotPreview } from "../HotPreview"
import { HeaderFold } from "../HeaderFold"
import {ActionPanel} from "../TouchOptions"
import {useTouchWorkspace} from "../ReaderBar"
import { OfflinePack } from "../OfflinePack"
import { useConnection } from "../useConnection"
import { ensureNoteDraft, onResume, recovered, useRecovery } from "../../cloud/drafts"
import {createPortal} from "react-dom"
import {storage} from "../../cloud/client"
import { useNoteCreation } from "./useNoteCreation"
import { lazy, Suspense, useEffect, useId, useRef, useState } from "react"
import {
  buildNotePatch,
  formatErrorMessage,
  formatTimestamp,
  getNote,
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

type Draft=Pick<NotesState,"draftBase"|"draftTitle"|"draftMarkdown"|"conflict"|"saveError"|"editorView">
type NoteSnapshot = Pick<NotesState, "mode" | "selectedNoteId" | "parked" | "editorView"> & Partial<Draft>
interface NotesState {
  parked:Record<string,Draft>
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

// If other edits still exceed quota, shrink the last good snapshot in place.
// Only a successful save may retire this entry. Keep all sibling revisions.
function retireSavedDraft(key: string, savedId: string, selectedId: string | null) {
  let previous = recovered<NoteSnapshot>(key)
  if (!previous) return
  const { mode, selectedNoteId, parked, editorView } = previous
  if ((mode === "create" ? "new" : selectedNoteId) === savedId) {
    previous = { mode: "view", selectedNoteId: selectedId, parked, editorView }
  } else if (parked?.[savedId]) {
    delete parked[savedId]
  } else return
  try {
    storage("sessionStorage").setItem("edit:" + key, JSON.stringify(previous))
  } catch { /* The failed recovery warning stays active. */ }
}

function createInitialNotesState(notebookId: string): NotesState {
  return {
    notebookId,
    notes: [],
    parked:{},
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

// Keep the original revision of every edited note. Restoring from a freshly
// fetched list would otherwise silently bypass the server's conflict check.
function openDraft(prev:NotesState,note:Note|null,discard=false):NotesState {
  const key=note?.id??"new"
  const parked={...prev.parked}
  const draftBase=prev.draftBase??prev.notes.find(n=>n.id===prev.selectedNoteId)??null
  const {draftTitle,draftMarkdown,conflict,saveError,editorView}=prev
  if(!discard && (prev.mode==="create"?draftTitle||draftMarkdown:draftBase&&buildNotePatch(draftBase,draftTitle,draftMarkdown))){
    parked[prev.mode==="create"?"new":draftBase!.id]={draftBase:prev.mode==="view"?draftBase:null,draftTitle,draftMarkdown,conflict,saveError,editorView}
  }
  const saved:Partial<Draft>=parked[key]??{}
  delete parked[key]
  return {...prev,parked,mode:note?"view":"create",selectedNoteId:note?.id??prev.selectedNoteId,
    draftTitle:note?.title??"",draftMarkdown:note?.markdown??"",draftBase:null,editorView:"edit",
    conflict:false,saveNotice:null,saveError:null,...saved}
}

export function NotesPanel({
  railHost,phone,editing,onEditing,onSelected,
  notebookId,
  hideRailTitle = false,
  selectedNoteId: externalSelectedNoteId = null,
  onNoteSaved,
  onDirtyChange,
  onOpenSource,
}: NotesPanelProps) {
  const online = useConnection()
  const draftKey = "note:"+notebookId
  const [state, setState] = useState<NotesState>(() => ({
    ...createInitialNotesState(notebookId),
    selectedNoteId:recovered<string>("selection:"+draftKey),
    ...recovered<NoteSnapshot>(draftKey),
  }))
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [refresh, setRefresh] = useState<AbortController | null>(null)

  // Consent to replace the draft applies only to the editor state at click time.
  useEffect(() => () => refresh?.abort(), [refresh, notebookId, state])

  useEffect(() => onResume(() => setLoadAttempt(n => n+1)), [])
  const activeNotebookRef = useRef(notebookId)
  activeNotebookRef.current = notebookId
  const onNoteSavedRef = useRef(onNoteSaved)
  onNoteSavedRef.current = onNoteSaved
  const onDirtyChangeRef = useRef(onDirtyChange)
  onDirtyChangeRef.current = onDirtyChange

  const opened=useRef<string|null>(null)
  useEffect(() => {
    if(!externalSelectedNoteId){opened.current=null;return}
    if(state.loading||state.saving||opened.current===externalSelectedNoteId)return
    const note=state.notes.find(n=>n.id===externalSelectedNoteId&&n.notebook_id===notebookId)
    if(!note)return
    opened.current=note.id
    onSelected?.()
    if(state.mode!=="view"||state.selectedNoteId!==note.id)setState(prev=>openDraft(prev,note))
  },[externalSelectedNoteId,notebookId,state.loading,state.saving,state.notes])

  const { createNote, resetCreation } = useNoteCreation()
  const mutationAbortRef = useRef<AbortController | null>(null)
  const savedDraft = useRef<string | null>(null)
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
                // Keep the deleted note's id distinct from a parked new draft.
                mode: "view", selectedNoteId: original.id, draftBase: original, conflict: true, saveNotice: null,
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

  const latest = effective.notes.find(item => item.id === effective.selectedNoteId)
  const pending=isDirty||Object.keys(effective.parked).length>0
  // A clean selection needs only its id. Reload its body and revision together
  // from the server instead of duplicating them while other drafts are parked.
  const snapshot: NoteSnapshot = {
    parked:effective.parked,editorView:effective.editorView,
    mode: effective.mode, selectedNoteId: effective.selectedNoteId,
    ...(isDirty && {
      conflict: effective.conflict, saveError: effective.saveError,
      draftBase: selectedNote, draftTitle: effective.draftTitle, draftMarkdown: effective.draftMarkdown,
    }),
  }
  const ready=!effective.loading&&!effective.loadError
  const [draftBlocked, setDraftBlocked] = useState(false)
  // A list refresh must not unregister edits while the editor is still live.
  useRecovery(draftKey,pending,snapshot,ready || pending)
  useEffect(()=>{
    const blocked = pending && !ensureNoteDraft(notebookId)
    if (blocked && savedDraft.current) retireSavedDraft(draftKey, savedDraft.current, effective.selectedNoteId)
    savedDraft.current = null
    setDraftBlocked(blocked)
  },[draftKey,notebookId,pending,snapshot,effective.selectedNoteId])
  useEffect(()=>{
    if(!ready)return
    try{
      storage("sessionStorage").setItem("selection:"+draftKey,JSON.stringify(effective.selectedNoteId))
    }catch{/* Selection is optional and independent of the draft. */}
  },[draftKey,ready,effective.selectedNoteId])
  useEffect(() => {
    onDirtyChangeRef.current?.(pending)
    if (!pending) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener("beforeunload", warn)
    return () => {
      window.removeEventListener("beforeunload", warn)
      onDirtyChangeRef.current?.(false)
    }
  }, [pending])

  function mayLeaveDraft() {
    return !isDirty || window.confirm("笔记有未保存的改动，确定离开当前笔记？")
  }

  function selectNote(note: Note) {
    if (note.notebook_id !== notebookId || state.notebookId !== notebookId) {
      return
    }
    onEditing?.(true)
    if(note.id!==selectedNote?.id)setState(prev=>openDraft(prev,note))
  }

  function startCreate() {
    if(!notebookId||state.notebookId!==notebookId||state.saving)return
    onEditing?.(true)
    if(state.mode==="create")return
    resetCreation()
    setState(prev=>openDraft(prev,null))
  }

  function cancelCreate() {
    if (state.notebookId !== notebookId || !mayLeaveDraft()) return
    if(phone)onEditing?.(false)
    setState((prev) => {
      if (prev.notebookId !== notebookId) return prev
      const fallback =
        (prev.selectedNoteId
          ? prev.notes.find((item) => item.id === prev.selectedNoteId)
          : null) ??
        prev.notes[0] ??
        null
      if(fallback)return openDraft(prev,fallback,true)
      return {...prev,mode:"view",selectedNoteId:null,draftTitle:"",draftMarkdown:"",draftBase:null,
        conflict:false,saveNotice:null,saveError:null}
    })
  }

  async function refreshNote() {
    if (!latest || refresh || !window.confirm("用最新保存的版本替换当前草稿？未保存的改动将丢失。")) return
    const controller = new AbortController()
    setRefresh(controller)
    try {
      const note = await getNote(notebookId, latest.id, controller.signal)
      if (controller.signal.aborted || activeNotebookRef.current !== notebookId) return
      if (note.id !== latest.id || note.notebook_id !== notebookId ||
          typeof note.updated_at !== "string" || !note.updated_at.trim() ||
          typeof note.title !== "string" || typeof note.markdown !== "string") {
        throw new Error("Invalid note response")
      }
      setState(prev => prev !== state ? prev : {
        ...prev,
        notes: sortByUpdatedDesc(prev.notes.map(item => item.id === note.id ? note : item)),
        draftTitle: note.title,
        draftMarkdown: note.markdown,
        draftBase: null,
        conflict: false,
        saveNotice: null,
        saveError: null,
      })
    } catch {
      if (controller.signal.aborted || activeNotebookRef.current !== notebookId) return
      setState(prev => prev !== state ? prev : {
        ...prev, saveError: "读取最新笔记失败，当前草稿已保留。请重试或另存为新笔记。",
      })
    } finally {
      setRefresh(null)
    }
  }

  async function handleSave(asCopy = false, overwrite = false) {
    if (!online) return
    if (
      !notebookId ||
      state.notebookId !== notebookId ||
      activeNotebookRef.current !== notebookId ||
      effective.saving
    ) {
      return
    }

    if (effective.conflict && !asCopy && !overwrite) {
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
    const submittedId = effective.mode === "create" ? "new" : effective.selectedNoteId
    // A delayed response acknowledges only the submitted text.
    const savedFields = (prev: NotesState, note: Note) => ({
      draftTitle: prev.draftTitle === effective.draftTitle ? note.title : prev.draftTitle,
      draftMarkdown: prev.draftMarkdown === effective.draftMarkdown ? note.markdown : prev.draftMarkdown,
      saveNotice: prev.draftTitle === effective.draftTitle && prev.draftMarkdown === effective.draftMarkdown
        ? "已保存并同步至来源「笔记」文件夹" : null,
    })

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

        savedDraft.current = submittedId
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
            ...savedFields(prev, created),
            saving: false,
            saveError: null,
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

    const base = overwrite ? latest : selectedNote
    if (!base) return
    const patch = buildNotePatch(
      base,
      effective.draftTitle,
      effective.draftMarkdown,
    )
    if (patch === null) {
      if (overwrite) setState(prev => ({...prev, draftBase:null, conflict:false, saveError:null}))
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
        { ...patch, expected_updated_at: base.updated_at },
        controller.signal,
      )

      if (
        controller.signal.aborted ||
        activeNotebookRef.current !== targetNotebookId ||
        updated.notebook_id !== targetNotebookId || updated.id !== targetNoteId
      ) {
        return
      }

      savedDraft.current = submittedId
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
          conflict: false,
          draftBase: null,
          ...(stillEditingUpdated && savedFields(prev, updated)),
          saving: false,
          saveError: null,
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

  // A deleted background note still has a route to Save As.
  const missing=Object.values(effective.parked).flatMap(({draftBase})=>
    draftBase&&draftBase.notebook_id===notebookId&&!effective.notes.some(n=>n.id===draftBase.id)?[draftBase]:[])
  if(selectedNote&&isDirty&&!latest)missing.unshift(selectedNote)
  const rail=(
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
            {effective.parked.new?"继续新笔记":"新建笔记"}
          </button>
              {!railHost&&!phone&&<HeaderFold surface="notes" />}
        </div>

        <div className="sn-journal-list-wrap">
          {ready&&missing.map(note=><button className="sn-journal-item-btn" type="button" key={note.id}
            disabled={effective.loading||effective.saving} onClick={()=>{
              onEditing?.(true)
              if(note.id===selectedNote?.id)return
              setState(prev=>({...openDraft(prev,note),conflict:true,saveError:"原笔记已删除，请另存为新笔记保留草稿。"}))
            }}>{note.title} · 已删除，保留草稿</button>)}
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
                        {effective.parked[note.id]||isSelected&&isDirty?"草稿 · ":""}{formatTimestamp(note.updated_at)}
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </aside>
  )
  return (
    <section className="sn-journal sn-notes-panel" aria-label="课程笔记"
      data-notes-view={railHost?"docked":phone?(editing&&showEditor?"edit":"list"):undefined}>
      {railHost?createPortal(<div className="sn-journal sn-notes-panel">{rail}</div>,railHost):rail}
      <div className="sn-journal-main">
        {!notebookId ? (
          <div className="sn-journal-empty">
            <p>未选择课程</p>
          </div>
        ) : showEditor ? (
          <>
            <div className="sn-journal-toolbar">
              {phone&&<button type="button" className="sn-journal-btn" onClick={()=>onEditing?.(false)}>返回列表</button>}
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
                    !online || effective.saving || (effective.mode === "view" && !isDirty)
                  }
                  onClick={() => void handleSave(Boolean(effective.conflict))}
                >
                  {effective.conflict ? "另存为新笔记" : effective.mode === "create" ? "创建笔记" : "保存"}
                </button>
              </div>
            </div>

            <div className="note-tools">
            {selectedNote && !isDirty && <NoteShare key={selectedNote.id} note={selectedNote}/>}
            {online && !isDirty && selectedNote && <OfflinePack key={notebookId} course={notebookId} note={selectedNote} />}
            </div>
            {!online && <p role="status">离线 · {isDirty ? "笔记尚未同步，保留本页，联网后点击保存。" : "可以继续编辑已打开的笔记。"}</p>}
            {effective.conflict && latest && <div className="sn-conflict">
              <span>其他设备已修改这篇笔记，草稿仍保留。</span>
              <button disabled={effective.loading || effective.saving || !!refresh} onClick={refreshNote}>
                {refresh ? "正在读取…" : "刷新取最新"}
              </button>
              <button disabled={effective.loading || effective.saving || !!refresh || !!effective.loadError} onClick={()=>{if(window.confirm("用当前草稿覆盖已读取的新版本？")) void handleSave(false,true)}}>覆盖最新版本</button>
            </div>}
            <div className="sn-journal-editor" onKeyDown={handleEditorKeyDown}
              onFocusCapture={()=>{if(!editing)onEditing?.(true)}}>
              {isDirty && !effective.conflict && selectedNote && latest && selectedNote.updated_at !== latest.updated_at && (
                <div className="sn-journal-alert" role="alert">
                  当前草稿基于旧版本，已保存的笔记有更新。请先核对内容。
                </div>
              )}
              {pending && draftBlocked && (
                <div className="sn-journal-alert" role="alert">
                  本课最新笔记改动未能暂存。请在离开前逐篇保存草稿。
                </div>
              )}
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
          <HotPreview course={notebookId} resource="notes"><div className="sn-journal-empty" role="status">
            <p>正在加载笔记…</p>
          </div></HotPreview>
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

function NoteShare({note}: {note: Note}) {
  const [open,setOpen]=useState(false)
  const touch=useTouchWorkspace()
  const [notice,setNotice] = useState("")
  const data = {title:note.title, text:note.markdown}
  const supported = typeof navigator.share === "function" && (!navigator.canShare || navigator.canShare(data))
  const actions=<>
    <p>将包含标题和正文，请先检查隐私信息。</p>
    {supported && <button className="sn-btn" type="button" onClick={async()=>{
      try { await navigator.share(data); setNotice("") }
      catch (error) {
        setNotice(error instanceof DOMException && error.name==="AbortError" ? "已取消" : "无法分享，请下载或手动复制正文。")
      }
    }}>打开系统分享</button>}
    {"download" in HTMLAnchorElement.prototype ? <button type="button" data-exam-export="md" className="sn-btn" onClick={()=>{
      const link=document.createElement("a")
      link.download="note.md"
      link.href=URL.createObjectURL(new Blob(["# "+note.title+"\n\n"+note.markdown],{type:"text/markdown;charset=utf-8"}))
      document.body.appendChild(link)
      link.click()
      link.remove()
      setTimeout(()=>URL.revokeObjectURL(link.href),30000)
    }}>下载 Markdown</button> : <span>可长按复制正文。</span>}
    <span role="status">{notice}</span>
  </>
  return touch ? <>
    <button className="sn-btn" onClick={()=>setOpen(true)}>分享已保存的笔记</button>
    {open && <ActionPanel label="分享笔记" dismiss={()=>setOpen(false)}>{actions}</ActionPanel>}
  </> : <details className="fusion-note-share"><summary>分享已保存的笔记</summary>{actions}</details>
}
