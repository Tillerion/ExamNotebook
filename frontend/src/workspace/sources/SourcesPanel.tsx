import {ChoiceRows} from "../TouchOptions"
import {Camera as Capture, Images as Gallery, Upload as SendFile, ClipboardPaste as Paste, NotebookPen as WriteNote, FolderPlus as NewFolder} from "lucide-react"
import { ChatSheet } from "../journal/ChatSheet"
import { Choice } from "./../Choice"
import { dispatchNotesUpdated } from "../journal/noteEvents"
import {
  useEffect,
  useLayoutEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type CSSProperties,
  type DragEvent,
  type FormEvent,
  type KeyboardEvent,
  type MouseEvent,
} from "react"
import { BookMarked } from "lucide-react"
import {
  IconChevronRight,
  IconClose,
  IconEdit,
  IconFolder,
  IconFolderNotes,
  IconFolderPlus,
  IconNote,
  IconPlus,
  SourceKindIcon,
} from "../icons"
import {
  ACCEPTED_SOURCE_EXTENSIONS,
  formatFileSize,
  getIndexActionLabel,
  getIndexStatusDescription,
  getIndexStatusLabel,
  getKindLabel,
  isIndexableSource,
  isUnsupportedLegacyOfficeSource,
  normalizeIndexStatus,
} from "./formatters"
import {
  beginSourcesListFetch,
  dispatchSourcesUpdated,
  getCachedSourceFolders,
  getCachedSources,
  removeCachedSource,
  setCachedSourceFolders,
  setCachedSources,
  SOURCES_UPDATED_EVENT,
  subscribeSourceFoldersCache,
  subscribeSourcesCache,
  upsertCachedSource,
} from "./sourceCache"
import {
  applyBatchRetryOutcome,
  filterSourcesByFilename,
  formatBatchCounts,
  isAbortLikeError,
  isDuplicateSourceError,
  runSequentialSourceImport,
  type BatchImportSummary,
  type FailedBatchFile,
  type SourceUploadProgress,
} from "./sourceImportQueue"
import {
  createSourceFolder,
  deleteSource,
  deleteSourceFolder,
  describeError,
  indexSource,
  listSourceFolders,
  listSources,
  moveSources,
  renameSourceFolder,renameWorkspaceSource,
  uploadSource,
  deletionScope,
  type SourceIndexOptions,
} from "./sourcesApi"
import { ReindexParserDialog } from "./ReindexParserDialog"
import { SourcePropertiesDialog } from "./SourcePropertiesDialog"
import type {
  SourceFolder,
  SourceIndexDisplayStatus,
  SourceItem,
  SourcesPanelProps,
} from "./types"
import "./sources.css"
import "./source-list-import.css"
import "../workspaceContextMenu.css"
import "../obsidian/obsidian.css"

const BACKGROUND_INDEX_POLL_MS = 700
const SOURCE_DRAG_MIME = "application/x-examnotebook-sources"
const FOLDER_AUTO_EXPAND_MS = 550

function FilterSearchIcon() {
  return (
    <svg
      viewBox="0 0 16 16"
      width={14}
      height={14}
      className="sn-icon"
      style={{ "--sn-icon-base": "14px" } as CSSProperties}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <circle cx="7" cy="7" r="4.25" />
      <path d="M10.25 10.25l3 3" />
    </svg>
  )
}

function DeleteTrashIcon() {
  return (
    <svg
      viewBox="0 0 16 16"
      width={13}
      height={13}
      className="sn-icon"
      style={{ "--sn-icon-base": "13px" } as CSSProperties}
      fill="none"
      stroke="currentColor"
      strokeWidth={1.55}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M2.75 4.25h10.5" />
      <path d="M6 4.25V3a.75.75 0 0 1 .75-.75h2.5A.75.75 0 0 1 10 3v1.25" />
      <path d="M4.25 4.25l.55 8.5a1 1 0 0 0 1 .95h4.4a1 1 0 0 0 1-.95l.55-8.5" />
      <path d="M6.75 7v4M9.25 7v4" />
    </svg>
  )
}

interface IndexFeedbackError {
  source: SourceItem
  message: string
}

interface IndexFeedbackNotice {
  tone: "success" | "warn"
  message: string
}

type DisplayRow =
  | {
      kind: "folder"
      folder: SourceFolder
      totalCount: number
      expanded: boolean
    }
  | {
      kind: "source"
      item: SourceItem
      inFolder: boolean
    }

type ContextMenuState =
  | {
      kind: "source"
      item: SourceItem
      x: number
      y: number
    }
  | {
      kind: "folder"
      folder: SourceFolder
      x: number
      y: number
    }

export function SourcesPanel({
  notebookId,
  selectedId,
  onSelect,
  onDoubleClick,
  confirmSourceDeletion,
  onSourceDeleted,
  refreshVersion = 0,
  onOpenNote,onNotes,organizing,
  onOpenObsidianMount,
}: SourcesPanelProps) {
  const [items, setItems] = useState<SourceItem[]>(
    () => getCachedSources(notebookId) ?? [],
  )
  const [folders, setFolders] = useState<SourceFolder[]>(
    () => getCachedSourceFolders(notebookId) ?? [],
  )
  const [loading, setLoading] = useState(() => !getCachedSources(notebookId))
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  const [filterQuery, setFilterQuery] = useState("")
  const [uploadProgress, setUploadProgress] =
    useState<SourceUploadProgress | null>(null)
  const [uploadNotice, setUploadNotice] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [failedFile, setFailedFile] = useState<File | null>(null)
  const [batchSummary, setBatchSummary] = useState<BatchImportSummary | null>(
    null,
  )
  const [dragOver, setDragOver] = useState(false)

  // Folder UI state
  const [collapsedFolderIds, setCollapsedFolderIds] = useState<
    ReadonlySet<string>
  >(() => new Set())
  const [creatingFolder, setCreatingFolder] = useState(false)
  const [newFolderName, setNewFolderName] = useState("")
  const [folderActionBusy, setFolderActionBusy] = useState(false)
  const [editingFolderId, setEditingFolderId] = useState<string | null>(null)
  const [editingFolderName, setEditingFolderName] = useState("")
  const [deleteFolderTarget, setDeleteFolderTarget] =
    useState<SourceFolder | null>(null)
  const [deleteFolderBusy, setDeleteFolderBusy] = useState(false)
  const [deleteFolderError, setDeleteFolderError] = useState<string | null>(
    null,
  )

  // Multi-select & drag-drop state
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const [draggingIds, setDraggingIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const [dragOverFolderId, setDragOverFolderId] = useState<string | null>(null)
  const [dragOverRoot, setDragOverRoot] = useState(false)
  const [movingBusy, setMovingBusy] = useState(false)
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null)
  const [propertiesSourceId, setPropertiesSourceId] = useState<string | null>(null)
  const [reindexSourceId, setReindexSourceId] = useState<string | null>(null)

  const [indexingIds, setIndexingIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const [indexNotice, setIndexNotice] = useState<IndexFeedbackNotice | null>(
    null,
  )
  const [indexError, setIndexError] = useState<IndexFeedbackError | null>(null)

  const [deleteTargets, setDeleteTargets] = useState<SourceItem[]>([])
  const [deleteBusy, setDeleteBusy] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)

  useEffect(()=>{if(!organizing)setSelectedIds(new Set())},[organizing])
  const [rename,setRename]=useState<{item:SourceItem,name:string}|null>(null)
  const [addSource,setAddSource]=useState(false)
  const [folderDraft,setFolderDraft]=useState<string|null>(null)
  const [directory,setDirectory]=useState("")
  const [pasteText,setPasteText]=useState<string|null>(null)
  useEffect(()=>{setDirectory("");setFolderDraft(null);setAddSource(false);setPasteText(null)},[notebookId])
  const destination=folders.some(f=>f.id===directory)?directory:null
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const uploadBtnRef = useRef<HTMLButtonElement | null>(null)
  const filterInputRef = useRef<HTMLInputElement | null>(null)
  const newFolderInputRef = useRef<HTMLInputElement | null>(null)
  const editFolderInputRef = useRef<HTMLInputElement | null>(null)
  function markRowActions(list: HTMLElement, target: EventTarget, attribute: string) {
    const row = (target as Element).closest<HTMLElement>(".sn-sources-item-wrap, .sn-sources-index-slot")
    const slot = row?.classList.contains("sn-sources-index-slot") ? row : row?.dataset.sourceId
      ? list.querySelector('.sn-sources-index-slot[data-source-id="' + CSS.escape(row.dataset.sourceId) + '"]')
      : row?.dataset.folderId
        ? list.querySelector('[data-folder-slot-id="' + CSS.escape(row.dataset.folderId) + '"]')
        : null
    const previous = list.querySelector("[" + attribute + "]")
    if (previous === slot) return
    previous?.removeAttribute(attribute)
    slot?.setAttribute(attribute, "")
  }
  const listRef = useRef<HTMLUListElement | null>(null)
  const contextMenuRef = useRef<HTMLDivElement | null>(null)
  const uploadAbortRef = useRef<AbortController | null>(null)
  // Capture the recipient of the confirmation when the dialog opens, not
  // when a button is pressed after a session change.
  const confirmScopeRef = useRef("")
  const deleteAbortRef = useRef<AbortController | null>(null)
  const deleteReturnFocusRef = useRef<HTMLElement | null>(null)
  const deleteCancelBtnRef = useRef<HTMLButtonElement | null>(null)
  const deleteDialogRef = useRef<HTMLDivElement | null>(null)
  const deleteFolderCancelBtnRef = useRef<HTMLButtonElement | null>(null)
  const indexAbortMapRef = useRef<Map<string, AbortController>>(new Map())
  const draggingSourceIdsRef = useRef<string[]>([])
  const lastSelectedIdRef = useRef<string | null>(null)
  const hoverExpandTimerRef = useRef<number | null>(null)
  const activeNotebookRef = useRef(notebookId)
  activeNotebookRef.current = notebookId

  const deleteDialogTitleId = useId()
  const deleteDialogDescId = useId()
  const deleteFolderTitleId = useId()
  const deleteFolderDescId = useId()

  const trimmedFilter = filterQuery.trim()
  const visibleItems = useMemo(
    () => filterSourcesByFilename(items, filterQuery),
    [items, filterQuery],
  )

  const folderIdSet = useMemo(
    () => new Set(folders.map((folder) => folder.id)),
    [folders],
  )

  const displayRows = useMemo<DisplayRow[]>(() => {
    if (folders.length === 0) {
      return visibleItems.map((item) => ({
        kind: "source",
        item,
        inFolder: false,
      }))
    }

    const totalByFolder = new Map<string, number>()
    for (const item of items) {
      if (item.folder_id && folderIdSet.has(item.folder_id)) {
        totalByFolder.set(
          item.folder_id,
          (totalByFolder.get(item.folder_id) ?? 0) + 1,
        )
      }
    }

    const visibleByFolder = new Map<string, SourceItem[]>()
    const rootItems: SourceItem[] = []
    for (const item of visibleItems) {
      if (item.folder_id && folderIdSet.has(item.folder_id)) {
        const list = visibleByFolder.get(item.folder_id) ?? []
        list.push(item)
        visibleByFolder.set(item.folder_id, list)
      } else {
        rootItems.push(item)
      }
    }

    const lowerQuery = trimmedFilter.toLowerCase()
    const rows: DisplayRow[] = []

    for (const folder of folders) {
      const folderVisibleItems = visibleByFolder.get(folder.id) ?? []
      const folderNameMatches =
        lowerQuery.length > 0 && folder.name.toLowerCase().includes(lowerQuery)

      if (lowerQuery.length > 0 && folderVisibleItems.length === 0 && !folderNameMatches) {
        continue
      }

      const expanded =
        lowerQuery.length > 0 ? true : !collapsedFolderIds.has(folder.id)

      rows.push({
        kind: "folder",
        folder,
        totalCount: totalByFolder.get(folder.id) ?? 0,
        expanded,
      })

      if (expanded) {
        const itemsToRender =
          folderNameMatches && folderVisibleItems.length === 0
            ? items.filter((entry) => entry.folder_id === folder.id)
            : folderVisibleItems
        for (const item of itemsToRender) {
          rows.push({ kind: "source", item, inFolder: true })
        }
      }
    }

    for (const item of rootItems) {
      rows.push({ kind: "source", item, inFolder: false })
    }

    return rows
  }, [folders, folderIdSet, items, visibleItems, trimmedFilter, collapsedFolderIds])

  const visibleSourceIds = useMemo(
    () =>
      displayRows
        .filter((row): row is Extract<DisplayRow, { kind: "source" }> => row.kind === "source")
        .map((row) => row.item.id),
    [displayRows],
  )

  const hasBackgroundIndexing = useMemo(
    () =>
      items.some(
        (item) =>
          isIndexableSource(item) &&
          normalizeIndexStatus(item.index_status, item.kind, item.filename) ===
            "indexing" &&
          !indexingIds.has(item.id),
      ),
    [items, indexingIds],
  )
  const hasLocalPdfIndexing = items.some((item) => item.kind === "pdf" && indexingIds.has(item.id))

  const draggingHasFolderedItem = useMemo(() => {
    if (draggingIds.size === 0) return false
    for (const item of items) {
      if (draggingIds.has(item.id) && item.folder_id) {
        return true
      }
    }
    return false
  }, [draggingIds, items])

  useEffect(() => {
    const abortMap = indexAbortMapRef.current
    return () => {
      uploadAbortRef.current?.abort()
      uploadAbortRef.current = null
      deleteAbortRef.current?.abort()
      deleteAbortRef.current = null
      if (hoverExpandTimerRef.current !== null) {
        window.clearTimeout(hoverExpandTimerRef.current)
        hoverExpandTimerRef.current = null
      }
      for (const controller of abortMap.values()) {
        controller.abort()
      }
      abortMap.clear()
    }
  }, [])

  useEffect(() => {
    const syncFromCache = () => {
      const cached = getCachedSources(notebookId)
      if (cached) {
        setItems(cached)
      }
    }
    const syncFoldersFromCache = () => {
      const cached = getCachedSourceFolders(notebookId)
      if (cached) {
        setFolders(cached)
      }
    }
    const unsubSources = subscribeSourcesCache(notebookId, syncFromCache)
    const unsubFolders = subscribeSourceFoldersCache(
      notebookId,
      syncFoldersFromCache,
    )
    return () => {
      unsubSources()
      unsubFolders()
    }
  }, [notebookId])

  useEffect(() => {
    if (!notebookId) return
    const handleSourcesUpdated = (event: Event) => {
      const custom = event as CustomEvent<{ notebookId?: string }>
      if (!custom.detail?.notebookId || custom.detail.notebookId === notebookId) {
        setReloadNonce((n) => n + 1)
      }
    }
    window.addEventListener(SOURCES_UPDATED_EVENT, handleSourcesUpdated)
    return () => {
      window.removeEventListener(SOURCES_UPDATED_EVENT, handleSourcesUpdated)
    }
  }, [notebookId])

  useEffect(() => {
    uploadAbortRef.current?.abort()
    uploadAbortRef.current = null
    deleteAbortRef.current?.abort()
    deleteAbortRef.current = null
    for (const controller of indexAbortMapRef.current.values()) {
      controller.abort()
    }
    indexAbortMapRef.current.clear()

    setUploadProgress(null)
    setUploadNotice(null)
    setUploadError(null)
    setFailedFile(null)
    setBatchSummary(null)
    setDragOver(false)
    setFilterQuery("")
    setIndexingIds(new Set())
    setIndexNotice(null)
    setIndexError(null)
    setDeleteTargets([])
    setDeleteBusy(false)
    setDeleteError(null)
    setCollapsedFolderIds(new Set())
    setCreatingFolder(false)
    setNewFolderName("")
    setEditingFolderId(null)
    setEditingFolderName("")
    setDeleteFolderTarget(null)
    setDeleteFolderBusy(false)
    setDeleteFolderError(null)
    setSelectedIds(new Set())
    setDraggingIds(new Set())
    setDragOverFolderId(null)
    setDragOverRoot(false)
    setContextMenu(null)
    setPropertiesSourceId(null)
    setReindexSourceId(null)
    lastSelectedIdRef.current = null
  }, [notebookId])

  const propertiesSource = useMemo(
    () => (propertiesSourceId ? items.find((entry) => entry.id === propertiesSourceId) ?? null : null),
    [propertiesSourceId, items],
  )

  const reindexSource = reindexSourceId
    ? items.find((entry) => entry.id === reindexSourceId && entry.notebook_id === notebookId)
    : undefined

  // Prune stale multi-selected IDs when items change
  useEffect(() => {
    setSelectedIds((prev) => {
      if (prev.size === 0) return prev
      const valid = new Set(items.map((entry) => entry.id))
      let changed = false
      const next = new Set<string>()
      for (const id of prev) {
        if (valid.has(id)) {
          next.add(id)
        } else {
          changed = true
        }
      }
      return changed ? next : prev
    })
  }, [items])

  // Close context menu on outside click / scroll / blur
  useEffect(() => {
    if (!contextMenu) return
    const handlePointerDown = (event: PointerEvent) => {
      if (
        contextMenuRef.current &&
        contextMenuRef.current.contains(event.target as Node)
      ) {
        return
      }
      setContextMenu(null)
    }
    const handleDismiss = (event: Event) => {
      if (event.type === "scroll" && event.target instanceof Node && contextMenuRef.current?.contains(event.target)) return
      setContextMenu(null)
    }
    window.addEventListener("pointerdown", handlePointerDown, true)
    window.addEventListener("scroll", handleDismiss, true)
    window.addEventListener("blur", handleDismiss)
    return () => {
      window.removeEventListener("pointerdown", handlePointerDown, true)
      window.removeEventListener("scroll", handleDismiss, true)
      window.removeEventListener("blur", handleDismiss)
    }
  }, [contextMenu])

  useEffect(() => {
    if (!creatingFolder) return
    const raf = window.requestAnimationFrame(() => {
      newFolderInputRef.current?.focus()
    })
    return () => window.cancelAnimationFrame(raf)
  }, [creatingFolder])

  useEffect(() => {
    if (!editingFolderId) return
    const raf = window.requestAnimationFrame(() => {
      editFolderInputRef.current?.focus()
      editFolderInputRef.current?.select()
    })
    return () => window.cancelAnimationFrame(raf)
  }, [editingFolderId])

  // PDF segments publish progress while either kind of index request is active.
  useEffect(() => {
    if (!notebookId || (!hasBackgroundIndexing && !hasLocalPdfIndexing)) return

    let disposed = false
    let timerId: number | null = null
    let activeController: AbortController | null = null

    const scheduleNext = () => {
      if (disposed) return
      timerId = window.setTimeout(() => {
        void pollOnce()
      }, BACKGROUND_INDEX_POLL_MS)
    }

    const pollOnce = async () => {
      if (disposed || activeNotebookRef.current !== notebookId) return
      activeController?.abort()
      const controller = new AbortController()
      activeController = controller
      const snapshotVersion = beginSourcesListFetch()
      try {
        const fetched = await listSources(notebookId, controller.signal)
        if (
          disposed ||
          controller.signal.aborted ||
          activeNotebookRef.current !== notebookId
        ) {
          return
        }
        const stored = setCachedSources(notebookId, fetched, {
          snapshotVersion,
        })
        setItems(stored)
        const stillIndexing = stored.some(
          (item) =>
            isIndexableSource(item) &&
            normalizeIndexStatus(item.index_status, item.kind, item.filename) ===
              "indexing",
        )
        if (stillIndexing || hasLocalPdfIndexing) {
          scheduleNext()
        }
      } catch {
        if (!disposed && activeNotebookRef.current === notebookId) {
          scheduleNext()
        }
      } finally {
        if (activeController === controller) {
          activeController = null
        }
      }
    }

    const handleVisibility = () => {
      if (document.visibilityState === "visible" && !disposed) {
        if (timerId !== null) {
          window.clearTimeout(timerId)
          timerId = null
        }
        void pollOnce()
      }
    }

    scheduleNext()
    document.addEventListener("visibilitychange", handleVisibility)

    return () => {
      disposed = true
      if (timerId !== null) {
        window.clearTimeout(timerId)
      }
      activeController?.abort()
      document.removeEventListener("visibilitychange", handleVisibility)
    }
  }, [notebookId, hasBackgroundIndexing, hasLocalPdfIndexing])

  useEffect(() => {
    if (deleteTargets.length === 0) return
    const raf = window.requestAnimationFrame(() => {
      deleteCancelBtnRef.current?.focus()
    })
    return () => window.cancelAnimationFrame(raf)
  }, [deleteTargets])

  useEffect(() => {
    if (!deleteFolderTarget) return
    const raf = window.requestAnimationFrame(() => {
      deleteFolderCancelBtnRef.current?.focus()
    })
    return () => window.cancelAnimationFrame(raf)
  }, [deleteFolderTarget])

  useEffect(() => {
    const cachedSources = getCachedSources(notebookId)
    const cachedFolders = getCachedSourceFolders(notebookId)
    setItems(cachedSources ?? [])
    setFolders(cachedFolders ?? [])
    setLoadError(null)
    setLoading(!cachedSources)

    if (!notebookId) {
      setLoading(false)
      return
    }

    const controller = new AbortController()
    const snapshotVersion = beginSourcesListFetch()
    void Promise.all([
      listSources(notebookId, controller.signal),
      listSourceFolders(notebookId, controller.signal).catch(
        () => [] as SourceFolder[],
      ),
    ])
      .then(([fetchedSources, fetchedFolders]) => {
        if (
          controller.signal.aborted ||
          activeNotebookRef.current !== notebookId
        ) {
          return
        }
        const storedSources = setCachedSources(notebookId, fetchedSources, {
          snapshotVersion,
        })
        const storedFolders = setCachedSourceFolders(notebookId, fetchedFolders)
        setItems(storedSources)
        setFolders(storedFolders)
        setLoading(false)
        setLoadError(null)
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          activeNotebookRef.current !== notebookId
        ) {
          return
        }
        setLoading(false)
        setLoadError(describeError(error, "读取资料列表失败。"))
      })

    return () => {
      controller.abort()
    }
  }, [notebookId, reloadNonce, refreshVersion])

  function refreshSourcesAfterIndexFailure(targetNotebook: string) {
    const refreshController = new AbortController()
    const snapshotVersion = beginSourcesListFetch()
    void listSources(targetNotebook, refreshController.signal)
      .then((fetched) => {
        if (
          refreshController.signal.aborted ||
          activeNotebookRef.current !== targetNotebook
        ) {
          return
        }
        const stored = setCachedSources(targetNotebook, fetched, {
          snapshotVersion,
        })
        setItems(stored)
      })
      .catch(() => {
        // Keep current cached items and show the primary index error message.
      })
  }

  function handleIndexSource(item: SourceItem, options?: SourceIndexOptions) {
    if (
      !notebookId ||
      item.notebook_id !== notebookId ||
      !isIndexableSource(item)
    ) {
      return
    }
    const targetNotebook = notebookId
    const key = `${targetNotebook}:${item.id}`
    if (indexAbortMapRef.current.has(key)) {
      return
    }

    const controller = new AbortController()
    indexAbortMapRef.current.set(key, controller)
    setIndexingIds((prev) => {
      const next = new Set(prev)
      next.add(item.id)
      return next
    })
    setIndexError((prev) => (prev?.source.id === item.id ? null : prev))
    setIndexNotice(null)

    const isCurrent = () =>
      indexAbortMapRef.current.get(key) === controller &&
      !controller.signal.aborted &&
      activeNotebookRef.current === targetNotebook

    void indexSource(targetNotebook, item.id, controller.signal, options)
      .then((updated) => {
        if (!isCurrent()) return
        setItems(upsertCachedSource(targetNotebook, updated))
        const normalized = normalizeIndexStatus(
          updated.index_status,
          updated.kind,
          updated.filename,
        )
        if (normalized === "no_text") {
          setIndexNotice({
            tone: "warn",
            message: `「${updated.filename}」无可提取文字，无法参与检索。`,
          })
        } else if (normalized === "ready") {
          setIndexNotice({
            tone: "success",
            message: `已建立索引：${updated.filename}`,
          })
        } else if (normalized === "failed") {
          setIndexError({
            source: updated,
            message: `「${updated.filename}」索引未能完成，请重试。`,
          })
        }
      })
      .catch((error: unknown) => {
        if (
          isAbortLikeError(error, controller.signal) ||
          activeNotebookRef.current !== targetNotebook
        ) {
          return
        }
        setIndexError({
          source: item,
          message: `「${item.filename}」${describeError(error, "建立索引失败。")}`,
        })
        refreshSourcesAfterIndexFailure(targetNotebook)
      })
      .finally(() => {
        if (indexAbortMapRef.current.get(key) === controller) {
          indexAbortMapRef.current.delete(key)
        }
        if (activeNotebookRef.current === targetNotebook) {
          setIndexingIds((prev) => {
            if (!prev.has(item.id)) return prev
            const next = new Set(prev)
            next.delete(item.id)
            return next
          })
        }
      })
  }

  async function runUploadTask(
    task: (ctx: {
      targetNotebook: string
      signal: AbortSignal
      isCurrent: () => boolean
    }) => Promise<void>,
  ) {
    if (!notebookId || uploadAbortRef.current) return
    const targetNotebook = notebookId
    const controller = new AbortController()
    uploadAbortRef.current = controller
    const isCurrent = () =>
      uploadAbortRef.current === controller &&
      !controller.signal.aborted &&
      activeNotebookRef.current === targetNotebook

    try {
      await task({ targetNotebook, signal: controller.signal, isCurrent })
    } finally {
      if (uploadAbortRef.current === controller) {
        uploadAbortRef.current = null
        if (activeNotebookRef.current === targetNotebook) {
          setUploadProgress(null)
        }
      }
    }
  }

  function handleUploadSingleFile(file: File, folderId?: string | null) {
    void runUploadTask(async ({ targetNotebook, signal, isCurrent }) => {
      setUploadProgress({
        mode: "single",
        currentIndex: 1,
        total: 1,
        filename: file.name,
      })
      setUploadError(null)
      setUploadNotice(null)
      setFailedFile(null)
      setBatchSummary(null)

      try {
        const created = await uploadSource(
          targetNotebook,
          file,
          signal,
          folderId ?? null,
        )
        if (!isCurrent()) return
        if (created.notebook_id !== targetNotebook) {
          setFailedFile(file)
          setUploadError("返回的资料不属于当前课程。")
          return
        }
        setItems(upsertCachedSource(targetNotebook, created))
        if (folderId) {
          setCollapsedFolderIds((prev) => {
            if (!prev.has(folderId)) return prev
            const next = new Set(prev)
            next.delete(folderId)
            return next
          })
        }
        dispatchSourcesUpdated(targetNotebook)
        setUploadNotice(`已导入：${created.filename}`)
        onSelect(created.id)
      } catch (error: unknown) {
        if (isAbortLikeError(error, signal) || !isCurrent()) return
        setFailedFile(file)
        setUploadError(describeError(error, "导入资料失败。"))
      }
    })
  }

  function handleUploadBatch(files: File[], folderId?: string | null) {
    if (files.length === 0) return
    void runUploadTask(async ({ targetNotebook, signal, isCurrent }) => {
      setUploadNotice(null)
      setUploadError(null)
      setFailedFile(null)
      setBatchSummary(null)

      const result = await runSequentialSourceImport({
        notebookId: targetNotebook,
        files,
        signal,
        upload: (nb, file, sig) => uploadSource(nb, file, sig, folderId ?? null),
        isActive: isCurrent,
        onProgress: (progress) => {
          if (isCurrent()) setUploadProgress(progress)
        },
        onImported: (created) => {
          if (isCurrent()) {
            setItems(upsertCachedSource(targetNotebook, created))
          }
        },
      })
      if (!result.aborted && isCurrent()) {
        if (folderId) {
          setCollapsedFolderIds((prev) => {
            if (!prev.has(folderId)) return prev
            const next = new Set(prev)
            next.delete(folderId)
            return next
          })
        }
        dispatchSourcesUpdated(targetNotebook)
        setBatchSummary(result.summary)
      }
    })
  }

  function handleRetryBatchItem(entry: FailedBatchFile) {
    void runUploadTask(async ({ targetNotebook, signal, isCurrent }) => {
      setUploadProgress({
        mode: "retry",
        currentIndex: 1,
        total: 1,
        filename: entry.file.name,
      })

      try {
        const created = await uploadSource(targetNotebook, entry.file, signal)
        if (!isCurrent()) return
        if (created.notebook_id !== targetNotebook) {
          setBatchSummary((prev) =>
            prev
              ? applyBatchRetryOutcome(prev, entry.id, {
                  kind: "failed",
                  message: "返回的资料不属于当前课程。",
                })
              : prev,
          )
          return
        }
        setItems(upsertCachedSource(targetNotebook, created))
        dispatchSourcesUpdated(targetNotebook)
        setBatchSummary((prev) =>
          prev
            ? applyBatchRetryOutcome(prev, entry.id, { kind: "imported" })
            : prev,
        )
      } catch (error: unknown) {
        if (isAbortLikeError(error, signal) || !isCurrent()) return
        setBatchSummary((prev) =>
          prev
            ? applyBatchRetryOutcome(
                prev,
                entry.id,
                isDuplicateSourceError(error)
                  ? { kind: "duplicate" }
                  : {
                      kind: "failed",
                      message: describeError(error, "导入资料失败。"),
                    },
              )
            : prev,
        )
      }
    })
  }

  function handleSelectedFiles(files: File[], folderId?: string | null) {
    if (files.length === 0 || !notebookId || uploadAbortRef.current) return
    if (files.length === 1) {
      handleUploadSingleFile(files[0], folderId)
      return
    }
    handleUploadBatch(files, folderId)
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? [])
    event.target.value = ""
    if (files.length > 0) {
      handleSelectedFiles(files,destination)
    }
  }

  function isInternalSourceDrag(event: DragEvent<HTMLElement>): boolean {
    return (
      draggingSourceIdsRef.current.length > 0 ||
      Array.from(event.dataTransfer.types).includes(SOURCE_DRAG_MIME)
    )
  }

  function readDraggedSourceIds(event: DragEvent<HTMLElement>): string[] {
    try {
      const raw = event.dataTransfer.getData(SOURCE_DRAG_MIME)
      if (raw) {
        const parsed = JSON.parse(raw)
        if (Array.isArray(parsed)) {
          return parsed.filter((id): id is string => typeof id === "string")
        }
      }
    } catch {
      // Fallback to ref
    }
    return [...draggingSourceIdsRef.current]
  }

  function clearHoverExpandTimer() {
    if (hoverExpandTimerRef.current !== null) {
      window.clearTimeout(hoverExpandTimerRef.current)
      hoverExpandTimerRef.current = null
    }
  }

  function handleDrop(event: DragEvent<HTMLElement>) {
    if (isInternalSourceDrag(event)) {
      event.preventDefault()
      clearHoverExpandTimer()
      setDragOverFolderId(null)
      setDragOverRoot(false)
      const ids = readDraggedSourceIds(event)
      draggingSourceIdsRef.current = []
      setDraggingIds(new Set())
      const needsMove = ids.some((id) => {
        const found = items.find((entry) => entry.id === id)
        return Boolean(found?.folder_id)
      })
      if (needsMove) {
        void handleMoveSourcesToFolder(ids, null)
      }
      return
    }

    if (!Array.from(event.dataTransfer.types).includes("Files")) {
      setDragOver(false)
      return
    }
    event.preventDefault()
    setDragOver(false)
    if (!notebookId || uploadAbortRef.current) return
    const files = Array.from(event.dataTransfer.files)
    if (files.length > 0) {
      handleSelectedFiles(files)
    }
  }

  async function handleCreateFolderSubmit(event: FormEvent) {
    event.preventDefault()
    if (!notebookId || folderActionBusy) return
    const trimmed = newFolderName.trim()
    if (!trimmed) {
      setCreatingFolder(false)
      setNewFolderName("")
      return
    }
    const targetNotebook = notebookId
    setFolderActionBusy(true)
    setUploadError(null)
    try {
      const created = await createSourceFolder(targetNotebook, trimmed)
      if (activeNotebookRef.current !== targetNotebook) return
      const nextFolders = setCachedSourceFolders(targetNotebook, [
        ...folders,
        created,
      ])
      setFolders(nextFolders)
      setCreatingFolder(false)
      setNewFolderName("")
      setUploadNotice(`已新建文件夹：${created.name}`)
      dispatchSourcesUpdated(targetNotebook)
    } catch (error: unknown) {
      if (activeNotebookRef.current !== targetNotebook) return
      setUploadError(describeError(error, "新建文件夹失败。"))
    } finally {
      if (activeNotebookRef.current === targetNotebook) {
        setFolderActionBusy(false)
      }
    }
  }

  function startRenameFolder(folder: SourceFolder) {
    if (folder.system_kind) return
    setContextMenu(null)
    setEditingFolderId(folder.id)
    setEditingFolderName(folder.name)
  }

  async function handleRenameFolderSubmit(
    event: FormEvent,
    folder: SourceFolder,
  ) {
    event.preventDefault()
    if (!notebookId || folderActionBusy) return
    const trimmed = editingFolderName.trim()
    if (!trimmed || trimmed === folder.name) {
      setEditingFolderId(null)
      setEditingFolderName("")
      return
    }
    const targetNotebook = notebookId
    setFolderActionBusy(true)
    setUploadError(null)
    try {
      const updated = await renameSourceFolder(
        targetNotebook,
        folder.id,
        trimmed,
      )
      if (activeNotebookRef.current !== targetNotebook) return
      const nextFolders = setCachedSourceFolders(
        targetNotebook,
        folders.map((entry) => (entry.id === updated.id ? updated : entry)),
      )
      setFolders(nextFolders)
      setEditingFolderId(null)
      setEditingFolderName("")
      setUploadNotice(`已重命名文件夹：${updated.name}`)
      dispatchSourcesUpdated(targetNotebook)
    } catch (error: unknown) {
      if (activeNotebookRef.current !== targetNotebook) return
      setUploadError(describeError(error, "重命名文件夹失败。"))
    } finally {
      if (activeNotebookRef.current === targetNotebook) {
        setFolderActionBusy(false)
      }
    }
  }

  function stopWaiting() {
    if (!deleteAbortRef.current) return
    deleteAbortRef.current.abort()
    deleteAbortRef.current = null
    setDeleteBusy(false)
    setDeleteFolderBusy(false)
    setUploadNotice("已停止等待，删除可能已完成，请刷新核对结果。")
    if (notebookId && confirmScopeRef.current === deletionScope()) {
      dispatchSourcesUpdated(notebookId)
      if (deleteTargets.length) dispatchNotesUpdated(notebookId)
    }
  }

  function openFolderConfirm(folder: SourceFolder) {
    if (deleteAbortRef.current || !notebookId || folder.notebook_id !== notebookId) return
    confirmScopeRef.current = deletionScope()
    setDeleteFolderError(null)
    setDeleteFolderTarget(folder)
  }

  function closeFolderConfirm() {
    stopWaiting()
    setDeleteFolderTarget(null)
    setDeleteFolderError(null)
  }

  async function handleConfirmDeleteFolder() {
    if (!notebookId || !deleteFolderTarget || deleteFolderBusy || deleteAbortRef.current) return
    if (confirmScopeRef.current !== deletionScope() || deleteFolderTarget.notebook_id !== notebookId) {
      setDeleteFolderError("工作区已切换，请刷新后重新确认。")
      return
    }
    const controller = new AbortController()
    deleteAbortRef.current = controller
    const targetNotebook = notebookId
    const target = deleteFolderTarget
    setDeleteFolderBusy(true)
    setDeleteFolderError(null)
    try {
      await deleteSourceFolder(targetNotebook, target.id, controller.signal)
      if (controller.signal.aborted || activeNotebookRef.current !== targetNotebook) return
      const nextFolders = setCachedSourceFolders(
        targetNotebook,
        (getCachedSourceFolders(targetNotebook) ?? folders).filter((entry) => entry.id !== target.id),
      )
      setFolders(nextFolders)
      const nextSources = setCachedSources(
        targetNotebook,
        (getCachedSources(targetNotebook) ?? items).map((entry) =>
          entry.folder_id === target.id
            ? { ...entry, folder_id: null }
            : entry,
        ),
      )
      setItems(nextSources)
      setDeleteFolderTarget(null)
      setDeleteFolderError(null)
      setUploadNotice(`已删除文件夹「${target.name}」，文件已保留在根目录`)
      dispatchSourcesUpdated(targetNotebook)
    } catch (error: unknown) {
      if (controller.signal.aborted || activeNotebookRef.current !== targetNotebook) return
      setDeleteFolderError(describeError(error, "删除文件夹失败。"))
    } finally {
      if (deleteAbortRef.current === controller) {
        deleteAbortRef.current = null
        setDeleteFolderBusy(false)
      }
    }
  }

  async function handleMoveSourcesToFolder(
    sourceIds: string[],
    targetFolderId: string | null,
  ) {
    if (!notebookId || sourceIds.length === 0 || movingBusy) return
    const uniqueIds = Array.from(new Set(sourceIds))
    const targetNotebook = notebookId
    setMovingBusy(true)
    setUploadError(null)
    try {
      const movedResult = await moveSources(
        targetNotebook,
        uniqueIds,
        targetFolderId,
      )
      if (activeNotebookRef.current !== targetNotebook) return
      const movedSet = new Set(uniqueIds)
      const nextSources = setCachedSources(
        targetNotebook,
        items.map((entry) =>
          movedSet.has(entry.id)
            ? { ...entry, folder_id: movedResult.folder_id }
            : entry,
        ),
      )
      setItems(nextSources)
      if (targetFolderId) {
        setCollapsedFolderIds((prev) => {
          if (!prev.has(targetFolderId)) return prev
          const next = new Set(prev)
          next.delete(targetFolderId)
          return next
        })
      }
      setSelectedIds(new Set())
      const targetName = targetFolderId
        ? folders.find((f) => f.id === targetFolderId)?.name ?? "文件夹"
        : "根目录"
      setUploadNotice(`已将 ${uniqueIds.length} 项移动到「${targetName}」`)
      dispatchSourcesUpdated(targetNotebook)
    } catch (error: unknown) {
      if (activeNotebookRef.current !== targetNotebook) return
      setUploadError(describeError(error, "移动资料失败。"))
    } finally {
      if (activeNotebookRef.current === targetNotebook) {
        setMovingBusy(false)
      }
    }
  }

  function toggleFolderExpanded(folderId: string) {
    setCollapsedFolderIds((prev) => {
      const next = new Set(prev)
      if (next.has(folderId)) {
        next.delete(folderId)
      } else {
        next.add(folderId)
      }
      return next
    })
  }

  function handleSourceRowClick(
    event: MouseEvent<HTMLButtonElement>,
    item: SourceItem,
  ) {
    setContextMenu(null)
    const isMetaToggle = organizing || event.ctrlKey || event.metaKey
    if (event.shiftKey) {
      event.preventDefault()
      const anchor =
        lastSelectedIdRef.current ??
        (selectedId && visibleSourceIds.includes(selectedId)
          ? selectedId
          : item.id)
      const anchorIdx = visibleSourceIds.indexOf(anchor)
      const targetIdx = visibleSourceIds.indexOf(item.id)
      if (anchorIdx !== -1 && targetIdx !== -1) {
        const start = Math.min(anchorIdx, targetIdx)
        const end = Math.max(anchorIdx, targetIdx)
        setSelectedIds(new Set(visibleSourceIds.slice(start, end + 1)))
      } else {
        setSelectedIds(new Set([item.id]))
      }
      return
    }

    if (isMetaToggle) {
      event.preventDefault()
      setSelectedIds((prev) => {
        const next = new Set(prev)
        if (
          !organizing && next.size === 0 &&
          selectedId &&
          selectedId !== item.id &&
          visibleSourceIds.includes(selectedId)
        ) {
          next.add(selectedId)
        }
        if (next.has(item.id)) {
          next.delete(item.id)
        } else {
          next.add(item.id)
        }
        return next
      })
      lastSelectedIdRef.current = item.id
      return
    }

    if (selectedIds.size > 0) {
      setSelectedIds(new Set())
    }
    lastSelectedIdRef.current = item.id
    onSelect(item.id)
  }

  function handleSourceDragStart(
    event: DragEvent<HTMLButtonElement>,
    item: SourceItem,
  ) {
    const dragIds =
      selectedIds.has(item.id) && selectedIds.size > 1
        ? Array.from(selectedIds)
        : [item.id]
    draggingSourceIdsRef.current = dragIds
    setDraggingIds(new Set(dragIds))
    event.dataTransfer.effectAllowed = "move"
    try {
      event.dataTransfer.setData(SOURCE_DRAG_MIME, JSON.stringify(dragIds))
      event.dataTransfer.setData("text/plain", item.filename)
    } catch {
      // Some synthetic drag events ignore setData
    }
  }

  function handleSourceDragEnd() {
    clearHoverExpandTimer()
    draggingSourceIdsRef.current = []
    setDraggingIds(new Set())
    setDragOverFolderId(null)
    setDragOverRoot(false)
  }

  function handleFolderDragOver(
    event: DragEvent<HTMLElement>,
    folder: SourceFolder,
    expanded: boolean,
  ) {
    const internal = isInternalSourceDrag(event)
    const externalFiles = Array.from(event.dataTransfer.types).includes("Files")
    if (!internal && !externalFiles) return
    event.preventDefault()
    event.stopPropagation()
    event.dataTransfer.dropEffect = internal
      ? "move"
      : !notebookId || uploadAbortRef.current
        ? "none"
        : "copy"
    setDragOver(false)
    setDragOverRoot(false)
    if (dragOverFolderId !== folder.id) {
      setDragOverFolderId(folder.id)
      clearHoverExpandTimer()
      if (!expanded) {
        hoverExpandTimerRef.current = window.setTimeout(() => {
          setCollapsedFolderIds((prev) => {
            if (!prev.has(folder.id)) return prev
            const next = new Set(prev)
            next.delete(folder.id)
            return next
          })
        }, FOLDER_AUTO_EXPAND_MS)
      }
    }
  }

  function handleFolderDrop(
    event: DragEvent<HTMLElement>,
    folder: SourceFolder,
  ) {
    const internal = isInternalSourceDrag(event)
    const externalFiles = Array.from(event.dataTransfer.types).includes("Files")
    if (!internal && !externalFiles) return
    event.preventDefault()
    event.stopPropagation()
    clearHoverExpandTimer()
    setDragOverFolderId(null)
    setDragOverRoot(false)
    setDragOver(false)

    if (internal) {
      const ids = readDraggedSourceIds(event)
      draggingSourceIdsRef.current = []
      setDraggingIds(new Set())
      if (ids.length > 0) {
        void handleMoveSourcesToFolder(ids, folder.id)
      }
      return
    }

    if (!notebookId || uploadAbortRef.current) return
    const files = Array.from(event.dataTransfer.files)
    if (files.length > 0) {
      handleSelectedFiles(files, folder.id)
    }
  }

  function handlePanelKeyDown(event: KeyboardEvent<HTMLElement>) {
    const target = event.target as HTMLElement | null
    const isInputTarget =
      target &&
      (target.tagName === "INPUT" ||
        target.tagName === "TEXTAREA" ||
        target.tagName === "SELECT" ||
        target.isContentEditable)
    if (isInputTarget || deleteFolderTarget || deleteTargets.length) return

    if (event.key === "Escape") {
      if (contextMenu) {
        event.preventDefault()
        setContextMenu(null)
        return
      }
      if (creatingFolder) {
        event.preventDefault()
        setCreatingFolder(false)
        setNewFolderName("")
        return
      }
      if (editingFolderId) {
        event.preventDefault()
        setEditingFolderId(null)
        setEditingFolderName("")
        return
      }
      if (selectedIds.size > 0) {
        event.preventDefault()
        setSelectedIds(new Set())
      }
      return
    }

    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a") {
      if (visibleSourceIds.length > 0) {
        event.preventDefault()
        setSelectedIds(new Set(visibleSourceIds))
      }
      return
    }

    if (event.key === "F2") {
      const folderEl = target?.closest<HTMLElement>("[data-folder-id]")
      const folderId = folderEl?.dataset.folderId
      if (folderId) {
        const folder = folders.find((f) => f.id === folderId)
        if (folder && !folder.system_kind) {
          event.preventDefault()
          startRenameFolder(folder)
        }
      }
      return
    }

    if (event.key === "Delete") {
      if (selectedIds.size > 0) {
        event.preventDefault()
        const targets = items.filter((entry) => selectedIds.has(entry.id))
        if (targets.length > 0) {
          openBatchDeleteConfirm(targets, target)
        }
        return
      }
      const sourceEl = target?.closest<HTMLElement>("[data-source-id]")
      const sourceId = sourceEl?.dataset.sourceId
      if (sourceId) {
        const source = items.find((entry) => entry.id === sourceId)
        if (source) {
          event.preventDefault()
          openDeleteConfirm(source, target)
        }
        return
      }
      const folderEl = target?.closest<HTMLElement>("[data-folder-id]")
      const folderId = folderEl?.dataset.folderId
      if (folderId) {
        const folder = folders.find((f) => f.id === folderId)
        if (folder && !folder.system_kind) {
          event.preventDefault()
          openFolderConfirm(folder)
        }
      }
    }
  }

  function handleFilterKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Escape" && filterQuery.length > 0) {
      event.preventDefault()
      setFilterQuery("")
    }
  }

  function clearFilter() {
    setFilterQuery("")
    filterInputRef.current?.focus()
  }

  function openDeleteConfirm(item: SourceItem, triggerEl: HTMLElement | null) {
    if (!notebookId || deleteBusy || item.notebook_id !== notebookId) return
    confirmScopeRef.current = deletionScope()
    deleteReturnFocusRef.current = triggerEl
    setDeleteError(null)
    setDeleteTargets([item])
  }

  function openBatchDeleteConfirm(
    targets: SourceItem[],
    triggerEl: HTMLElement | null,
  ) {
    if (!notebookId || deleteBusy || targets.length === 0) return
    confirmScopeRef.current = deletionScope()
    deleteReturnFocusRef.current = triggerEl
    setDeleteError(null)
    setDeleteTargets(targets)
  }

  function closeDeleteConfirm() {
    stopWaiting()
    const returnEl = deleteReturnFocusRef.current
    deleteReturnFocusRef.current = null
    setDeleteTargets([])
    setDeleteError(null)
    window.requestAnimationFrame(() => {
      if (returnEl && returnEl.isConnected) {
        returnEl.focus()
      }
    })
  }

  function handleDeleteDialogKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      closeDeleteConfirm()
      return
    }
    if (event.key === "Tab" && deleteDialogRef.current) {
      const focusable = Array.from(
        deleteDialogRef.current.querySelectorAll<HTMLButtonElement>(
          "button:not(:disabled)",
        ),
      )
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
  }

  async function handleConfirmDelete() {
    if (!notebookId || deleteTargets.length === 0 || deleteBusy || deleteAbortRef.current) return
    const targetNotebook = notebookId
    if (confirmScopeRef.current !== deletionScope() || deleteTargets.some(item => item.notebook_id !== notebookId)) {
      setDeleteError("工作区已切换，请刷新后重新确认。")
      return
    }
    const targets = [...deleteTargets]
    if (confirmSourceDeletion && !confirmSourceDeletion(targets.map(item => item.id))) return
    const targetIdSet = new Set(targets.map((entry) => entry.id))
    const remainingIds = visibleSourceIds.filter((id) => !targetIdSet.has(id))

    const scope = confirmScopeRef.current
    const controller = new AbortController()
    deleteAbortRef.current = controller
    setDeleteBusy(true)
    setDeleteError(null)

    for (const target of targets) {
      const targetKey = `${targetNotebook}:${target.id}`
      const activeIndexController = indexAbortMapRef.current.get(targetKey)
      if (activeIndexController) {
        activeIndexController.abort()
        indexAbortMapRef.current.delete(targetKey)
      }
    }

    const notifyDeleted = () => {
      dispatchSourcesUpdated(targetNotebook)
      if (targets.some(item => item.note_id && deletedIds.includes(item.id))) {
        dispatchNotesUpdated(targetNotebook)
      }
    }
    const deletedIds: string[] = []
    try {
      for (const target of targets) {
        if (controller.signal.aborted || activeNotebookRef.current !== targetNotebook) return
        if (scope !== deletionScope()) throw new Error("工作区已切换，请刷新核对删除结果。")
        const id = target.id
        await deleteSource(targetNotebook, id, controller.signal)
        if (controller.signal.aborted || activeNotebookRef.current !== targetNotebook) return
        if (scope !== deletionScope()) throw new Error("工作区已切换，请刷新核对删除结果。")
        deletedIds.push(id)
        setItems(removeCachedSource(targetNotebook, id))
        setSelectedIds(prev => { const next = new Set(prev); next.delete(id); return next })
        setIndexingIds(prev => { const next = new Set(prev); next.delete(id); return next })
        setIndexError(prev => prev?.source.id === id ? null : prev)
        setDeleteTargets(prev => prev.filter(entry => entry.id !== id))
        onSourceDeleted?.(id)
      }
      setDeleteTargets([])
      setDeleteError(null)
      deleteReturnFocusRef.current = null
      setUploadError(null)
      setFailedFile(null)
      setUploadNotice(
        targets.length === 1
          ? `已删除：${targets[0].filename}`
          : `已删除 ${deletedIds.length} 份资料`,
      )
      notifyDeleted()
      window.requestAnimationFrame(() => {
        if (activeNotebookRef.current !== targetNotebook) return
        const nextFocusId = remainingIds[0]
        const nextRowBtn = nextFocusId
          ? listRef.current?.querySelector<HTMLButtonElement>(
              `[data-source-id="${nextFocusId}"] button`,
            )
          : null
        if (nextRowBtn) {
          nextRowBtn.focus()
        } else {
          uploadBtnRef.current?.focus()
        }
      })
    } catch (error: unknown) {
      if (
        controller.signal.aborted ||
        activeNotebookRef.current !== targetNotebook
      ) {
        return
      }
      if (deletedIds.length > 0 && scope === deletionScope()) notifyDeleted()
      setDeleteError(describeError(error, "删除资料失败，请稍后重试。"))
    } finally {
      if (deleteAbortRef.current === controller) {
        deleteAbortRef.current = null
        if (activeNotebookRef.current === targetNotebook) {
          setDeleteBusy(false)
        }
      }
    }
  }

  function openSourceContextMenu(
    event: MouseEvent<HTMLElement>,
    item: SourceItem,
  ) {
    event.preventDefault()
    event.stopPropagation()
    setContextMenu({
      kind: "source",
      item,
      x: event.clientX,
      y: event.clientY,
    })
  }

  function openFolderContextMenu(
    event: MouseEvent<HTMLElement>,
    folder: SourceFolder,
  ) {
    event.preventDefault()
    event.stopPropagation()
    setContextMenu({
      kind: "folder",
      folder,
      x: event.clientX,
      y: event.clientY,
    })
  }

  const isUploading = Boolean(uploadProgress)
  const batchToneClass = batchSummary
    ? batchSummary.failedItems.length > 0
      ? "has-failures"
      : batchSummary.duplicate > 0
        ? "has-duplicates"
        : "is-complete"
    : ""

  const deleteTargetIds = useMemo(
    () => new Set(deleteTargets.map((entry) => entry.id)),
    [deleteTargets],
  )

  useLayoutEffect(() => {
    const menu = contextMenuRef.current
    if (!contextMenu || !menu) return
    const position = () => {
      const { width, height } = menu.getBoundingClientRect()
      menu.style.left = Math.max(8, Math.min(contextMenu.x, window.innerWidth - width - 8)) + "px"
      menu.style.top = Math.max(8, Math.min(contextMenu.y, window.innerHeight - height - 8)) + "px"
    }
    position()
    window.addEventListener("resize", position)
    return () => window.removeEventListener("resize", position)
  }, [contextMenu, folders])

  const contextSourceBatchIds = useMemo(() => {
    if (!contextMenu || contextMenu.kind !== "source") return []
    if (selectedIds.has(contextMenu.item.id) && selectedIds.size > 1) {
      return Array.from(selectedIds)
    }
    return [contextMenu.item.id]
  }, [contextMenu, selectedIds])

  return (
    <section
      className={`sn-sources-panel${dragOver ? " is-drag-over" : ""}`}
      aria-label="课程来源库"
      onKeyDown={handlePanelKeyDown}
      onDragOver={(e) => {
        if (isInternalSourceDrag(e)) {
          e.preventDefault()
          e.dataTransfer.dropEffect = "move"
          return
        }
        if (Array.from(e.dataTransfer.types).includes("Files")) {
          e.preventDefault()
          e.dataTransfer.dropEffect =
            !notebookId || uploadAbortRef.current ? "none" : "copy"
          if (notebookId && !uploadAbortRef.current && !dragOver) {
            setDragOver(true)
          }
        }
      }}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          setDragOver(false)
          setDragOverFolderId(null)
          setDragOverRoot(false)
          clearHoverExpandTimer()
        }
      }}
      onDrop={handleDrop}
    >
      <div className="sn-sources-action-bar">
        <div className="sn-sources-action-row">
          <h2 className="fusion-only">来源</h2>
          {addSource && <ChatSheet className="fusion-create source-add" aria-label="添加来源" dismiss={()=>folderDraft!==null?setFolderDraft(null):setAddSource(false)}>
            {folderDraft!==null ? <div data-study-layer="source-folders">
              <button type="button" onClick={()=>setFolderDraft(null)}>‹ 返回添加来源</button>
              <h3>保存到 · 根目录</h3>
              <ChoiceRows label="目标目录" options={[["","根目录"],...folders.map(f=>[f.id,f.name])]} value={folderDraft} onChange={setFolderDraft}/>
              <button type="button" onClick={()=>{setDirectory(folderDraft);setFolderDraft(null)}}>确认目录</button>
            </div> : <>
            <button className="choice-trigger" onClick={()=>setFolderDraft(destination??"")}>保存到 <span>{folders.find(f=>f.id===destination)?.name || "根目录"} ›</span></button>
            <button onClick={()=>{setAddSource(false);fileInputRef.current?.click()}}><SendFile color="#2678cb"/>上传文件</button>
            <button onClick={()=>{setCreatingFolder(true);setNewFolderName("");setAddSource(false)}}><NewFolder color="#cb8524"/>新建文件夹</button>
            {["拍照","相册"].map((label,i)=><label key={label}>{i?<Gallery color="#895ad4"/>:<Capture color="#159b83"/>}{label}<input type="file" hidden accept="image/*" capture={i?undefined:"environment"} multiple={!!i} onChange={e=>{handleFileChange(e);setAddSource(false)}}/></label>)}
            <button onClick={()=>{setAddSource(false);onNotes?.()}}><WriteNote color="#088a78"/>笔记</button>
            <button onClick={()=>setPasteText("")}><Paste color="#bb5b65"/>粘贴文字</button>
            {pasteText!==null && <><textarea autoFocus placeholder="输入或粘贴内容" value={pasteText} onChange={e=>setPasteText(e.target.value)}/>
              <button disabled={!pasteText.trim()} onClick={()=>{
                handleSelectedFiles([new File([pasteText],"笔记-"+Date.now()+".md",{type:"text/markdown"})],destination)
                setPasteText(null);setAddSource(false)
              }}>保存为资料</button></>}
            <button onClick={()=>setAddSource(false)}>取消</button></>}
          </ChatSheet>}
          <button
            ref={uploadBtnRef}
            type="button"
            className="sn-sources-upload-btn"
            disabled={!notebookId || isUploading}
            onClick={e=>e.currentTarget.closest("[data-fusion]:not([data-fusion=desktop])")?setAddSource(true):fileInputRef.current?.click()}
          >
            <IconPlus size={14} />
            <span className="fusion-legacy">{isUploading ? "正在导入…" : "导入资料"}</span>
            <span className="fusion-only">{isUploading?"导入中":"添加"}</span>
          </button>
          <button
            type="button"
            className="sn-sources-new-folder-btn"
            disabled={!notebookId || folderActionBusy}
            aria-label="新建文件夹"
            title="新建文件夹"
            onClick={() => {
              setCreatingFolder((prev) => !prev)
              setNewFolderName("")
              setUploadError(null)
            }}
          >
            <IconFolderPlus size={15} />
          </button>
          {onOpenObsidianMount && (
            <button
              type="button"
              className="sn-sources-new-folder-btn"
              disabled={!notebookId}
              aria-label="挂载 Obsidian 活来源"
              title="挂载 Obsidian 活来源（只读参与本课检索）"
              data-testid="sources-obsidian-mount-btn"
              onClick={onOpenObsidianMount}
            >
              <BookMarked size={14.5} />
            </button>
          )}
        </div>
        <input
          ref={fileInputRef}
          className="sn-sources-file-input"
          type="file"
          multiple
          accept={ACCEPTED_SOURCE_EXTENSIONS}
          aria-label="选择要导入的资料文件"
          onChange={handleFileChange}
        />

        {creatingFolder && (
          <form
            className="sn-sources-folder-create-form"
            onSubmit={(e) => void handleCreateFolderSubmit(e)}
          >
            <input
              ref={newFolderInputRef}
              type="text"
              className="sn-sources-folder-input"
              aria-label="新建文件夹名称"
              placeholder="输入文件夹名称…"
              value={newFolderName}
              maxLength={60}
              disabled={folderActionBusy}
              onChange={(e) => setNewFolderName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") {
                  e.preventDefault()
                  setCreatingFolder(false)
                  setNewFolderName("")
                }
              }}
            />
            <button
              type="submit"
              className="sn-sources-inline-btn sn-sources-folder-submit-btn"
              disabled={folderActionBusy || !newFolderName.trim()}
            >
              创建
            </button>
            <button
              type="button"
              className="sn-sources-inline-btn sn-sources-folder-cancel-btn"
              disabled={folderActionBusy}
              onClick={() => {
                setCreatingFolder(false)
                setNewFolderName("")
              }}
            >
              取消
            </button>
          </form>
        )}

        <div className="sn-sources-filter-wrap">
          <span className="sn-sources-filter-icon" aria-hidden="true">
            <FilterSearchIcon />
          </span>
          <input
            ref={filterInputRef}
            type="text"
            role="searchbox"
            className="sn-sources-filter-input"
            value={filterQuery}
            onChange={(e) => setFilterQuery(e.target.value)}
            onKeyDown={handleFilterKeyDown}
            placeholder="搜索课程资料"
            aria-label="按文件名筛选来源"
            disabled={!notebookId}
            autoComplete="off"
            spellCheck={false}
          />
          {filterQuery.length > 0 && (
            <button
              type="button"
              className="sn-sources-filter-clear"
              onClick={clearFilter}
              aria-label="清除筛选"
            >
              <IconClose size={12} />
            </button>
          )}
        </div>
      </div>

      {selectedIds.size > 0 && (
        <div
          className="sn-sources-batch-select-bar"
          role="region"
          aria-label="批量操作栏"
        >
          <span className="sn-sources-batch-select-count">
            已选 {selectedIds.size} 项
          </span>
          <div className="sn-sources-batch-select-actions">
            {folders.length > 0 && (
              <Choice
                className="sn-sources-batch-move-select"
                aria-label="批量移动到文件夹"
                value=""
                disabled={movingBusy}
                onChange={(e) => {
                  const val = e.target.value
                  if (!val) return
                  const targetFolder = val === "__root__" ? null : val
                  void handleMoveSourcesToFolder(
                    Array.from(selectedIds),
                    targetFolder,
                  )
                }}
              >
                <option value="">移动到…</option>
                <option value="__root__">根目录（移出文件夹）</option>
                {folders.map((folder) => (
                  <option key={folder.id} value={folder.id}>
                    {folder.system_kind === "notes"
                      ? `${folder.name}（笔记库）`
                      : folder.name}
                  </option>
                ))}
              </Choice>
            )}
            <button
              type="button"
              className="sn-sources-batch-action-btn is-danger"
              disabled={deleteBusy}
              onClick={(event) => {
                const targets = items.filter((entry) =>
                  selectedIds.has(entry.id),
                )
                openBatchDeleteConfirm(targets, event.currentTarget)
              }}
            >
              删除
            </button>
            <button
              type="button"
              className="sn-sources-batch-action-btn"
              onClick={() => setSelectedIds(new Set())}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {draggingIds.size > 0 && draggingHasFolderedItem && (
        <div
          className={`sn-sources-root-dropzone${dragOverRoot ? " is-active" : ""}`}
          data-testid="sources-root-dropzone"
          onDragOver={(e) => {
            if (!isInternalSourceDrag(e)) return
            e.preventDefault()
            e.stopPropagation()
            e.dataTransfer.dropEffect = "move"
            setDragOverFolderId(null)
            setDragOverRoot(true)
          }}
          onDragLeave={() => setDragOverRoot(false)}
          onDrop={(e) => {
            if (!isInternalSourceDrag(e)) return
            e.preventDefault()
            e.stopPropagation()
            setDragOverRoot(false)
            setDragOverFolderId(null)
            const ids = readDraggedSourceIds(e)
            draggingSourceIdsRef.current = []
            setDraggingIds(new Set())
            if (ids.length > 0) {
              void handleMoveSourcesToFolder(ids, null)
            }
          }}
        >
          拖放到此处移出文件夹（根目录）
        </div>
      )}

      {uploadProgress && (
        <div className="sn-sources-banner sn-sources-status" role="status">
          <span className="sn-sources-progress-text">
            {uploadProgress.mode === "batch"
              ? `正在导入 ${uploadProgress.currentIndex}/${uploadProgress.total}：${uploadProgress.filename}`
              : uploadProgress.mode === "retry"
                ? `正在重试：${uploadProgress.filename}`
                : `正在上传：${uploadProgress.filename}`}
          </span>
        </div>
      )}

      {uploadNotice && !uploadError && (
        <div className="sn-sources-banner sn-sources-success" role="status">
          <span>{uploadNotice}</span>
          <button
            type="button"
            className="sn-sources-dismiss"
            onClick={() => setUploadNotice(null)}
            aria-label="关闭提示"
          >
            ×
          </button>
        </div>
      )}

      {uploadError && (
        <div className="sn-sources-banner sn-sources-error" role="alert">
          <p className="sn-sources-error-text">{uploadError}</p>
          <div className="sn-sources-banner-actions">
            {failedFile && (
              <button
                type="button"
                className="sn-sources-inline-btn"
                disabled={isUploading}
                onClick={() => handleUploadSingleFile(failedFile)}
              >
                重试
              </button>
            )}
            <button
              type="button"
              className="sn-sources-inline-btn"
              onClick={() => {
                setUploadError(null)
                setFailedFile(null)
              }}
            >
              关闭
            </button>
          </div>
        </div>
      )}

      {indexNotice && !indexError && (
        <div
          className={`sn-sources-banner ${
            indexNotice.tone === "warn"
              ? "sn-sources-warn"
              : "sn-sources-success"
          }`}
          role="status"
        >
          <span>{indexNotice.message}</span>
          <button
            type="button"
            className="sn-sources-dismiss"
            onClick={() => setIndexNotice(null)}
            aria-label="关闭索引提示"
          >
            ×
          </button>
        </div>
      )}

      {indexError && (
        <div
          className="sn-sources-banner sn-sources-error"
          data-testid="sources-index-error"
          role="alert"
        >
          <p className="sn-sources-error-text">{indexError.message}</p>
          <div className="sn-sources-banner-actions">
            <button
              type="button"
              className="sn-sources-inline-btn"
              disabled={indexingIds.has(indexError.source.id)}
              onClick={() => {
                const latest =
                  items.find((entry) => entry.id === indexError.source.id) ??
                  indexError.source
                setReindexSourceId(latest.id)
              }}
            >
              重试
            </button>
            <button
              type="button"
              className="sn-sources-inline-btn"
              onClick={() => setIndexError(null)}
            >
              关闭
            </button>
          </div>
        </div>
      )}

      {batchSummary && (
        <div
          className={`sn-sources-batch-card ${batchToneClass}`}
          role={batchSummary.failedItems.length > 0 ? "alert" : "status"}
        >
          <div className="sn-sources-batch-head">
            <span
              className="sn-sources-batch-counts"
              data-testid="sources-batch-counts"
            >
              {formatBatchCounts(batchSummary)}
            </span>
            <button
              type="button"
              className="sn-sources-dismiss"
              onClick={() => setBatchSummary(null)}
              aria-label="关闭导入汇总"
            >
              ×
            </button>
          </div>

          {batchSummary.failedItems.length > 0 && (
            <ul
              className="sn-sources-failed-list"
              aria-label="导入失败文件列表"
            >
              {batchSummary.failedItems.map((entry) => (
                <li
                  key={entry.id}
                  className="sn-sources-failed-row"
                  data-failed-filename={entry.file.name}
                >
                  <div className="sn-sources-failed-meta">
                    <span
                      className="sn-sources-failed-name"
                      title={entry.file.name}
                    >
                      {entry.file.name}
                    </span>
                    <span className="sn-sources-failed-reason">
                      {entry.message}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="sn-sources-inline-btn sn-sources-failed-retry-btn"
                    disabled={isUploading}
                    aria-label={`重试导入 ${entry.file.name}`}
                    onClick={() => handleRetryBatchItem(entry)}
                  >
                    重试
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {loadError && items.length > 0 && (
        <div className="sn-sources-banner sn-sources-error" role="alert">
          <p className="sn-sources-error-text">{loadError}</p>
          <button
            type="button"
            className="sn-sources-inline-btn"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            重试
          </button>
        </div>
      )}

      {loading && items.length === 0 && folders.length === 0 ? (
        <div className="sn-sources-empty" role="status">
          正在加载来源列表…
        </div>
      ) : loadError && items.length === 0 && folders.length === 0 ? (
        <div className="sn-sources-empty sn-sources-error-box" role="alert">
          <p>{loadError}</p>
          <button
            type="button"
            className="sn-sources-inline-btn"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            重试
          </button>
        </div>
      ) : items.length === 0 && folders.length === 0 ? (
        <div className="sn-sources-empty" data-empty-kind="empty-course">
          <p className="fusion-only">点击「添加」导入资料。</p>
          <p className="fusion-legacy">暂无来源文件，点击「导入资料」或拖入文件。</p>
        </div>
      ) : displayRows.length === 0 && trimmedFilter.length > 0 ? (
        <div
          className="sn-sources-empty sn-sources-no-results"
          data-empty-kind="no-matches"
          role="status"
        >
          <p>未找到名称包含「{trimmedFilter}」的文件。</p>
          <button
            type="button"
            className="sn-sources-inline-btn"
            onClick={clearFilter}
          >
            清除筛选
          </button>
        </div>
      ) : (
        <div className="sn-sources-list-scroll has-index-actions"
          onPointerOver={event => {
            if (event.pointerType !== "touch") markRowActions(event.currentTarget, event.target, "data-row-hover")
          }}
          onPointerLeave={event => event.currentTarget.querySelector("[data-row-hover]")?.removeAttribute("data-row-hover")}
          onPointerDownCapture={event => event.currentTarget.querySelector("[data-row-focus]")?.removeAttribute("data-row-focus")}
          onFocus={event => {
            if (event.target.matches(":focus-visible")) markRowActions(event.currentTarget, event.target, "data-row-focus")
          }}
          onBlur={event => event.currentTarget.querySelector("[data-row-focus]")?.removeAttribute("data-row-focus")}
        >
          <ul
            ref={listRef}
            className="sn-sources-list"
            aria-label="来源文件列表"
          >
            {displayRows.map((row) => {
              if (row.kind === "folder") {
                const { folder, totalCount, expanded } = row
                const isNotesFolder = folder.system_kind === "notes"
                const isEditing = editingFolderId === folder.id
                const isDropTarget = dragOverFolderId === folder.id

                return (
                  <li
                    key={`folder:${folder.id}`}
                    className={`sn-sources-item-wrap sn-sources-folder-item${
                      isDropTarget ? " is-drop-target" : ""
                    }`}
                    data-folder-id={folder.id}
                    data-system-kind={folder.system_kind ?? "custom"}
                    onDragOver={(e) => handleFolderDragOver(e, folder, expanded)}
                    onDragLeave={(e) => {
                      if (
                        !e.currentTarget.contains(
                          e.relatedTarget as Node | null,
                        )
                      ) {
                        if (dragOverFolderId === folder.id) {
                          setDragOverFolderId(null)
                        }
                        clearHoverExpandTimer()
                      }
                    }}
                    onDrop={(e) => handleFolderDrop(e, folder)}
                    onContextMenu={(e) => openFolderContextMenu(e, folder)}
                  >
                    {isEditing ? (
                      <form
                        className="sn-sources-folder-rename-form"
                        onSubmit={(e) => void handleRenameFolderSubmit(e, folder)}
                      >
                        <input
                          ref={editFolderInputRef}
                          type="text"
                          className="sn-sources-folder-rename-input"
                          aria-label={`重命名文件夹 ${folder.name}`}
                          value={editingFolderName}
                          maxLength={60}
                          disabled={folderActionBusy}
                          onChange={(e) => setEditingFolderName(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Escape") {
                              e.preventDefault()
                              setEditingFolderId(null)
                              setEditingFolderName("")
                            }
                          }}
                          onBlur={() => {
                            if (!folderActionBusy) {
                              setEditingFolderId(null)
                              setEditingFolderName("")
                            }
                          }}
                        />
                      </form>
                    ) : (
                      <button
                        type="button"
                        className={`sn-sources-row sn-sources-folder-row${
                          isNotesFolder ? " is-notes-folder" : ""
                        }${isDropTarget ? " is-drop-target" : ""}`}
                        aria-expanded={expanded}
                        title={
                          isNotesFolder
                            ? `${folder.name}（课程笔记库，共 ${totalCount} 篇，自动索引可引用）`
                            : `${folder.name}（共 ${totalCount} 项，可拖入文件或右键管理）`
                        }
                        onClick={e=>{if(e.currentTarget.closest("[data-fusion]:not([data-fusion=desktop])"))setDirectory(collapsedFolderIds.has(folder.id)?folder.id:"");toggleFolderExpanded(folder.id)}}
                      >
                        <span
                          className={`sn-sources-folder-chevron${
                            expanded ? " is-expanded" : ""
                          }`}
                          aria-hidden="true"
                        >
                          <IconChevronRight size={12} />
                        </span>
                        <span
                          className={`sn-sources-row-icon ${
                            isNotesFolder
                              ? "sn-folder-icon-notes"
                              : "sn-folder-icon-custom"
                          }`}
                          aria-hidden="true"
                        >
                          {isNotesFolder ? (
                            <IconFolderNotes size={16} />
                          ) : (
                            <IconFolder size={15} />
                          )}
                        </span>
                        <span className="sn-sources-folder-name">
                          {folder.name}
                        </span>
                        <span className="sn-sources-folder-count">
                          {totalCount}
                        </span>
                      </button>
                    )}
                    {!editingFolderId && <button className="source-options" aria-label={"文件夹操作 "+folder.name} onClick={e=>openFolderContextMenu(e,folder)}>•••</button>}
                  </li>
                )
              }

              const { item, inFolder } = row
              const active = item.id === selectedId
              const isMultiSelected = selectedIds.has(item.id)
              const isDragging = draggingIds.has(item.id)
              const kindLabel = getKindLabel(item.kind)
              const indexable = isIndexableSource(item)
              const showUnsupportedOfficeStatus =
                isUnsupportedLegacyOfficeSource(item)
              const isRowIndexing = indexingIds.has(item.id)
              const displayStatus: SourceIndexDisplayStatus = isRowIndexing
                ? "indexing"
                : normalizeIndexStatus(
                    item.index_status,
                    item.kind,
                    item.filename,
                  )
              const statusLabel = displayStatus === "ready" && item.index_image_method === "image_meta"
                ? "仅元数据" : getIndexStatusLabel(displayStatus)
              const pdfProgress = item.index_pdf_progress
              const pageStatus = pdfProgress
                ? `${pdfProgress.processed_pages}/${pdfProgress.total_pages} 页` : null
              const statusDesc = [
                getIndexStatusDescription(displayStatus),
                pageStatus && `分段已处理 ${pageStatus}`,
                displayStatus === "ready" && item.index_parser
                  ? `引擎 ${item.index_parser === "builtin" ? "内置" : item.index_parser}` : null,
                displayStatus === "ready" && item.index_fallback ? "已回退" : null,
                item.index_image_method === "image_meta" ? "未识别出图片正文" : null,
              ].filter(Boolean).join(" · ")

              return (
                <li
                  key={item.id}
                  className={`sn-sources-item-wrap${
                    inFolder ? " is-in-folder" : ""
                  }`}
                  data-source-id={item.id}
                  data-has-status={((indexable || showUnsupportedOfficeStatus) && displayStatus !== "ready") || !!item.obsidian_link || undefined}
                  data-folder-member={item.folder_id ?? ""}
                  data-note-id={item.note_id ?? undefined}
                  data-index-status={displayStatus}
                >
                  <button
                    type="button"
                    draggable={!isUploading && !editingFolderId}
                    className={`sn-sources-row${active ? " is-selected" : ""}${
                      isMultiSelected ? " is-multi-selected" : ""
                    }${isDragging ? " is-dragging" : ""}`}
                    aria-current={active ? "true" : undefined}
                    aria-selected={isMultiSelected ? "true" : undefined}
                    title={
                      indexable || showUnsupportedOfficeStatus
                        ? `${item.filename} (${kindLabel}, ${formatFileSize(item.size)} · ${statusLabel}：${statusDesc})`
                        : `${item.filename} (${kindLabel}, ${formatFileSize(item.size)})`
                    }
                    onClick={(e) => handleSourceRowClick(e, item)}
                    onAuxClick={e=>{if(e.button===1){e.preventDefault();onDoubleClick?.(item.id)}}}
                    onDoubleClick={() => onDoubleClick?.(item.id)}
                    onDragStart={(e) => handleSourceDragStart(e, item)}
                    onDragEnd={handleSourceDragEnd}
                    onContextMenu={(e) => openSourceContextMenu(e, item)}
                  >
                    <span className="sn-sources-row-icon" aria-hidden="true">
                      {item.note_id ? (
                        <IconNote size={15} className="sn-file-icon-note" />
                      ) : (
                        <SourceKindIcon kind={item.kind} size={16} />
                      )}
                    </span>
                    <span className="sn-sr-only">{kindLabel}文件：</span>
                    <span
                      id={`sn-source-name-${item.id}`}
                      className="sn-sources-filename" title={item.filename}
                    >
                      {item.forge_provenance ? item.filename.replace(/^Forge 生成 · /, "") : item.filename}
                    </span>
                    <small className="fusion-only">{kindLabel} · {formatFileSize(item.size)}</small>
                    {item.obsidian_link && (
                      <span
                        className="sn-obs-live-badge"
                        title={`Obsidian 活来源：${item.obsidian_link.vault_name}/${item.obsidian_link.rel_path}`}
                      >
                        OB
                      </span>
                    )}
                    {(indexable || showUnsupportedOfficeStatus) && (
                      <span
                        className="sn-sources-index-state" title={statusLabel}
                        data-index-status={displayStatus}
                      >
                        <span className="sn-sr-only">，索引状态：</span>
                        <span
                          className="sn-sources-index-dot"
                          aria-hidden="true"
                        />
                        {pageStatus && displayStatus === "failed" ? (
                          <span className="sn-sources-index-copy">
                            <span>{statusLabel}</span>
                            <span>{pageStatus}</span>
                          </span>
                        ) : (
                          <span>{pageStatus && displayStatus === "indexing" ? pageStatus : statusLabel}</span>
                        )}
                      </span>
                    )}
                  </button>
                  <button className="source-options" aria-label={"资料操作 "+item.filename} onClick={e=>openSourceContextMenu(e,item)}>•••</button>
                </li>
              )
            })}
          </ul>

          <div
            className="sn-sources-index-col"
            role="group"
            aria-label="资料操作"
          >
            {displayRows.map((row) => {
              if (row.kind === "folder") {
                const { folder } = row
                return (
                  <div
                    key={`folder-slot:${folder.id}`}
                    className="sn-sources-index-slot is-folder-slot"
                    data-folder-slot-id={folder.id}
                  >
                    {folder.system_kind === "notes" && (
                      <span
                        className="sn-sources-system-badge"
                        title="保存笔记后自动同步并建立可引用索引"
                      >
                        笔记库
                      </span>
                    )}
                    {!folder.system_kind && (
                      <>
                        <button
                          type="button"
                          className="sn-sources-folder-action-btn"
                          aria-label={`重命名文件夹 ${folder.name}`}
                          title="重命名文件夹 (F2)"
                          disabled={folderActionBusy}
                          onClick={() => startRenameFolder(folder)}
                        >
                          <IconEdit size={13} />
                        </button>
                        <button
                          type="button"
                          className="sn-sources-delete-btn"
                          aria-label={`删除文件夹 ${folder.name}`}
                          title="删除文件夹（保留其中的文件）"
                          disabled={folderActionBusy || deleteFolderBusy}
                          onClick={() => {
                            openFolderConfirm(folder)
                          }}
                        >
                          <DeleteTrashIcon />
                        </button>
                      </>
                    )}
                  </div>
                )
              }

              const { item } = row
              const indexable = isIndexableSource(item)
              const isLocalIndexing = indexingIds.has(item.id)
              const displayStatus: SourceIndexDisplayStatus = isLocalIndexing
                ? "indexing"
                : normalizeIndexStatus(
                    item.index_status,
                    item.kind,
                    item.filename,
                  )
              const isRowIndexing = displayStatus === "indexing"
              const isRowDeleting = deleteBusy && deleteTargetIds.has(item.id)
              const actionLabel = getIndexActionLabel(displayStatus)
              const ariaActionLabel =
                displayStatus === "indexing"
                  ? `正在为 ${item.filename} 建立索引`
                  : displayStatus === "failed"
                    ? `重试索引 ${item.filename}`
                    : displayStatus === "ready" || displayStatus === "no_text"
                      ? `重新索引 ${item.filename}`
                      : `为 ${item.filename} 建立索引`

              return (
                <div
                  key={item.id}
                  className={`sn-sources-index-slot${selectedId===item.id?" is-selected":""}`}
                  data-alert={displayStatus==="failed"||isRowIndexing||undefined}
                  data-multi={selectedIds.has(item.id) || undefined}
                  data-source-id={item.id}
                >
                  {item.note_id && onOpenNote && (
                    <button
                      type="button"
                      className="sn-sources-note-edit-btn"
                      aria-label={`编辑笔记 ${item.filename}`}
                      title="在笔记编辑器中打开"
                      onClick={() => onOpenNote(item.note_id!)}
                    >
                      <IconEdit size={12} />
                    </button>
                  )}
                  {indexable && (
                    <div
                      className="sn-sources-index-group"
                      role="group"
                      aria-label={`${item.filename} 索引操作`}
                    >
                      <button
                        type="button"
                        className={`sn-sources-index-btn${
                          displayStatus === "failed" ? " is-retry" : ""
                        }`}
                        disabled={isRowIndexing || isRowDeleting}
                        aria-label={actionLabel}
                        aria-describedby={`sn-source-name-${item.id}`}
                        title={`${ariaActionLabel}（${getIndexStatusDescription(displayStatus)}）`}
                        onClick={() => {
                          if (displayStatus === "not_indexed") handleIndexSource(item)
                          else setReindexSourceId(item.id)
                        }}
                      >
                        <span aria-hidden="true">{isRowIndexing ? "…" : "↻"}</span>
                        {displayStatus !== "ready" && <span className="sn-sr-only">{actionLabel}</span>}
                      </button>
                    </div>
                  )}
                  <button
                    type="button"
                    className="sn-sources-delete-btn"
                    disabled={isRowDeleting}
                    aria-label={`删除 ${item.filename}`}
                    title={`删除 ${item.filename}`}
                    onClick={(event) =>
                      openDeleteConfirm(item, event.currentTarget)
                    }
                  >
                    <DeleteTrashIcon />
                  </button>
                </div>
              )
            })}
          </div>
        </div>
      )}

      {rename && notebookId && <ChatSheet className="fusion-create source-add" aria-label="重命名资料" dismiss={()=>setRename(null)}>
        <input autoFocus value={rename.name} aria-label="资料名" onChange={e=>setRename({...rename,name:e.target.value})}/>
        <button onClick={()=>setRename(null)}>取消</button>
        <button disabled={!rename.name.trim() || rename.name===rename.item.filename} onClick={async()=>{
          const target=notebookId
          setRename(null)
          try{
            const updated=await renameWorkspaceSource(target,rename.item,rename.name)
            if(activeNotebookRef.current!==target)return
            setItems(upsertCachedSource(target,updated))
            dispatchSourcesUpdated(target)
          }catch(error){if(activeNotebookRef.current===target)setUploadError(describeError(error,"重命名失败"))}
        }}>保存名称</button>
      </ChatSheet>}
      {contextMenu && (
        <div
          ref={contextMenuRef}
          className="sn-sources-context-menu"
          role="menu"
          aria-label={
            contextMenu.kind === "folder" ? "文件夹操作菜单" : "来源操作菜单"
          }
        >
          {contextMenu.kind === "folder" ? (
            <>
              <button
                type="button"
                role="menuitem"
                className="sn-sources-context-item"
                onClick={() => {
                  toggleFolderExpanded(contextMenu.folder.id)
                  setContextMenu(null)
                }}
              >
                {collapsedFolderIds.has(contextMenu.folder.id)
                  ? "展开文件夹"
                  : "折叠文件夹"}
              </button>
              {!contextMenu.folder.system_kind && (
                <>
                  <button
                    type="button"
                    role="menuitem"
                    className="sn-sources-context-item"
                    onClick={() => startRenameFolder(contextMenu.folder)}
                  >
                    重命名 (F2)
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="sn-sources-context-item is-danger"
                    onClick={() => {
                      openFolderConfirm(contextMenu.folder)
                      setContextMenu(null)
                    }}
                  >
                    删除文件夹
                  </button>
                </>
              )}
            </>
          ) : (
            <>
              <button
                type="button"
                role="menuitem"
                className="sn-sources-context-item"
                onClick={() => {
                  onSelect(contextMenu.item.id)
                  setContextMenu(null)
                }}
              >
                打开阅读
              </button>
              {!contextMenu.item.note_id && !contextMenu.item.obsidian_link && !contextMenu.item.forge_provenance &&
                <button type="button" role="menuitem" className="sn-sources-context-item" onClick={()=>{
                  setRename({item:contextMenu.item,name:contextMenu.item.filename});setContextMenu(null)
                }}>重命名资料</button>}
              {contextMenu.item.note_id && onOpenNote && (
                <button
                  type="button"
                  role="menuitem"
                  className="sn-sources-context-item"
                  onClick={() => {
                    onOpenNote(contextMenu.item.note_id!)
                    setContextMenu(null)
                  }}
                >
                  编辑笔记
                </button>
              )}
              {folders.length > 0 && (
                <div className="sn-sources-context-section">
                  <span className="sn-sources-context-label">
                    {contextSourceBatchIds.length > 1
                      ? `移动已选 ${contextSourceBatchIds.length} 项到`
                      : "移动到"}
                  </span>
                  {contextMenu.item.folder_id && (
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-sources-context-item"
                      onClick={() => {
                        void handleMoveSourcesToFolder(
                          contextSourceBatchIds,
                          null,
                        )
                        setContextMenu(null)
                      }}
                    >
                      根目录（移出文件夹）
                    </button>
                  )}
                  {folders
                    .filter((f) => f.id !== contextMenu.item.folder_id)
                    .map((folder) => (
                      <button
                        key={folder.id}
                        type="button"
                        role="menuitem"
                        className="sn-sources-context-item"
                        onClick={() => {
                          void handleMoveSourcesToFolder(
                            contextSourceBatchIds,
                            folder.id,
                          )
                          setContextMenu(null)
                        }}
                      >
                        {folder.name}
                      </button>
                    ))}
                </div>
              )}
              {isIndexableSource(contextMenu.item) && (
                <button
                  type="button"
                  role="menuitem"
                  className="sn-sources-context-item"
                  disabled={
                    indexingIds.has(contextMenu.item.id) ||
                    normalizeIndexStatus(
                      contextMenu.item.index_status,
                      contextMenu.item.kind,
                      contextMenu.item.filename,
                    ) === "indexing"
                  }
                  onClick={() => {
                    setReindexSourceId(contextMenu.item.id)
                    setContextMenu(null)
                  }}
                >
                  重新索引
                </button>
              )}
              {contextSourceBatchIds.length <= 1 && (
                <button
                  type="button"
                  role="menuitem"
                  className="sn-sources-context-item"
                  data-testid="source-context-properties-btn"
                  onClick={() => {
                    setPropertiesSourceId(contextMenu.item.id)
                    setContextMenu(null)
                  }}
                >
                  属性
                </button>
              )}
              <div className="sn-sources-context-sep" />
              <button
                type="button"
                role="menuitem"
                className="sn-sources-context-item is-danger"
                onClick={() => {
                  const targets = items.filter((entry) =>
                    contextSourceBatchIds.includes(entry.id),
                  )
                  openBatchDeleteConfirm(targets, null)
                  setContextMenu(null)
                }}
              >
                {contextSourceBatchIds.length > 1
                  ? `删除已选 ${contextSourceBatchIds.length} 项`
                  : "删除"}
              </button>
            </>
          )}
        </div>
      )}

      {deleteTargets.length > 0 && (
        <div
          className="sn-sources-delete-backdrop"
          onClick={(event) => {
            if (event.target === event.currentTarget) {
              closeDeleteConfirm()
            }
          }}
          onKeyDown={handleDeleteDialogKeyDown}
        >
          <div
            ref={deleteDialogRef}
            className="sn-sources-delete-dialog"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby={deleteDialogTitleId}
            aria-describedby={deleteDialogDescId}
          >
            <div className="sn-sources-delete-head">
              <h2 id={deleteDialogTitleId} className="sn-sources-delete-title">
                {deleteTargets.length === 1 ? "删除资料" : "批量删除资料"}
              </h2>
              <button
                type="button"
                className="sn-sources-delete-close"
                aria-label="关闭确认框"
                onClick={closeDeleteConfirm}
              >
                <IconClose size={14} />
              </button>
            </div>
            <div className="sn-sources-delete-body">
              <p id={deleteDialogDescId} className="sn-sources-delete-text">
                {deleteTargets.length === 1
                  ? deleteTargets[0].note_id
                    ? `确定删除笔记来源「${deleteTargets[0].filename}」？关联的课程笔记也会同步删除，已保存会话中的引用摘录仍会保留。`
                    : `确定从当前课程删除「${deleteTargets[0].filename}」？已保存会话中的引用摘录仍会保留，导入前的外部原文件不受影响。`
                  : `确定从当前课程删除选中的 ${deleteTargets.length} 份资料？关联笔记将同步删除，已保存会话中的引用摘录仍会保留。`}
              </p>
              {deleteError && (
                <p className="sn-sources-delete-error" role="alert">
                  {deleteError}
                </p>
              )}
              <div className="sn-sources-delete-actions">
                <button
                  ref={deleteCancelBtnRef}
                  type="button"
                  className="sn-sources-inline-btn"
                  onClick={closeDeleteConfirm}
                >
                  {deleteBusy ? "停止等待" : "取消"}
                </button>
                <button
                  type="button"
                  className="sn-sources-inline-btn sn-sources-confirm-delete-btn"
                  disabled={deleteBusy}
                  onClick={() => void handleConfirmDelete()}
                >
                  {deleteBusy ? "正在删除…" : "确认删除"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {deleteFolderTarget && (
        <div
          className="sn-sources-delete-backdrop"
          onClick={(event) => {
            if (event.target === event.currentTarget) closeFolderConfirm()
          }}
        >
          <div
            className="sn-sources-delete-dialog"
            role="alertdialog"
            aria-modal="true"
            onKeyDown={event => {
              if (event.key === "Escape") {
                event.stopPropagation()
                closeFolderConfirm()
              }
            }}
            aria-labelledby={deleteFolderTitleId}
            aria-describedby={deleteFolderDescId}
          >
            <div className="sn-sources-delete-head">
              <h2 id={deleteFolderTitleId} className="sn-sources-delete-title">
                删除文件夹
              </h2>
              <button
                type="button"
                className="sn-sources-delete-close"
                aria-label="关闭确认框"
                onClick={closeFolderConfirm}
              >
                <IconClose size={14} />
              </button>
            </div>
            <div className="sn-sources-delete-body">
              <p id={deleteFolderDescId} className="sn-sources-delete-text">
                确定删除文件夹「{deleteFolderTarget.name}
                」？其中的文件不会被删除，会自动移回根目录。
              </p>
              {deleteFolderError && (
                <p className="sn-sources-delete-error" role="alert">
                  {deleteFolderError}
                </p>
              )}
              <div className="sn-sources-delete-actions">
                <button
                  ref={deleteFolderCancelBtnRef}
                  type="button"
                  className="sn-sources-inline-btn"
                  onClick={closeFolderConfirm}
                >
                  {deleteFolderBusy ? "停止等待" : "取消"}
                </button>
                <button
                  type="button"
                  className="sn-sources-inline-btn sn-sources-confirm-delete-btn"
                  disabled={deleteFolderBusy}
                  onClick={() => void handleConfirmDeleteFolder()}
                >
                  {deleteFolderBusy ? "正在删除…" : "确认删除"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {propertiesSource && (
        <SourcePropertiesDialog
          notebookId={notebookId}
          source={propertiesSource}
          onClose={() => setPropertiesSourceId(null)}
          onReindex={
            isIndexableSource(propertiesSource)
              ? (target) => setReindexSourceId(target.id)
              : undefined
          }
          reindexing={indexingIds.has(propertiesSource.id)}
          reindexDialogOpen={Boolean(reindexSource)}
          reindexError={indexError?.source.id === propertiesSource.id ? indexError.message : undefined}
        />
      )}
      {reindexSource && (
        <ReindexParserDialog
          key={reindexSource.id}
          source={reindexSource}
          busy={indexingIds.has(reindexSource.id)}
          onClose={() => setReindexSourceId(null)}
          onConfirm={(options) => {
            setReindexSourceId(null)
            handleIndexSource(reindexSource, options)
          }}
        />
      )}
    </section>
  )
}
