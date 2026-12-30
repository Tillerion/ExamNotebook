import { documentPinch } from "../documentPinch"
import { hasActiveTextSelection } from "../useSwipePager"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { SelectDropdown, SettingSwitch, type SelectDropdownOption } from "../components"
import { CustomOptions } from "./CustomOptions"
import { LayoutTemplate, Settings2 } from "lucide-react"
import { HeaderFold } from "../HeaderFold"
import {ActionPanel} from "../TouchOptions"
import {ReaderSlot} from "../ReaderBar"
import {supports, storage as scopedBookStorage} from "../../cloud/client"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { BookPublication, hasHandout } from "./BookPublication"
import { BookBudgetPreview, ChapterMaterialPreview } from "./ChapterMaterialPreview"
import { GradingContext, ReadingActions } from "../StudyPreferences"
import { useContext, useCallback, useEffect, useMemo, useRef, useState } from "react"
import {
  AlertTriangle,
  ArrowDown,
  ArrowLeft,
  ArrowRight,
  ArrowUp,
  BookmarkPlus,
  Ellipsis,
  Maximize,
  Minimize,
  PenLine,
  Type,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Clock,
  Download,
  Edit3,
  Flame,
  HelpCircle,
  ListTree,
  Loader2,
  Menu,
  Play,
  Plus,
  RefreshCw,
  RotateCw,
  Save,
  Sparkles,
  StickyNote,
  Trash2,
  Wand2,
} from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { SaveToNoteDialog } from "../journal/rich/SaveToNoteDialog"
import { RichMarkdownDocument } from "../journal/v4/RichMarkdownDocument"
import { SafeMarkdownContent } from "../markdown"
import { DraftCardSkeleton } from "../motion"
import { listSources } from "../sources/sourcesApi"
import { BookLayoutPopover } from "./BookLayoutPopover"
import { BookPaginatedReader } from "./BookPaginatedReader"
import { BookSelectionBar, type BookSelectionContext } from "./BookSelectionBar"
import { BookSideCompanion } from "./BookSideCompanion"
import {
  loadBookReaderPrefs,
  resolveEffectiveBookLayout,
  saveBookReaderPrefs,
  type BookReaderPreferences,
  type BookReadingLayout,
  type BookTurnEffect,
  type BookTurnSpeed,
} from "./bookPagination"
import { ForgeModelPicker } from "./ForgeModelPicker"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { NumberStepper } from "./NumberStepper"
import { PublishForgeSourceButton } from "./PublishForgeSourceButton"
import {
  BOOK_DEPTH_OPTIONS,
  BOOK_WRITING_STYLE_GROUPS,
  BOOK_WRITING_STYLE_OPTIONS,
  compileAllStudyBookChapters,
  compileStudyBookChapter,
  confirmStudyBookOutline,
  createStudyBookOutline,
  deleteStudyBook,
  downloadForgeFileBlob,
  generateStudyBookWidget,
  getStudyBook,
  listStudyBooks,
  patchStudyBookReaderState,
  rewriteStudyBookBlock,
  saveStudyBookFlashcard,
  saveStudyBookMistake,
  studyBookExportUrl,
  suggestStudyBookChapterGoals,
  switchStudyBookChapterStyle,
  updateStudyBookBlockManual,
  updateStudyBookConfig,
  updateStudyBookOutline,
  createBookmark,
  listBookmarks,
  type BlockRewritePreset,
  type BookBlockItem,
  type BookBlockNote,
  type BookBlockWidget,
  type BookChapterItem,
  type BookChapterStyleVariantSummary,
  type BookDepthPreset,
  type BookDetailItem,
  type BookSummaryItem,
  type BookWidgetMode,
  type BookWritingStyle,
  type ChapterPriority,
  type ForgeFeedItem,
  type ForgeJob,
  type ForgeJobKind,
  type ForgeModelSelection,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import { bookAnswerIndex } from "./choiceOptions"
import "./forge.css"

const bookSummaryCache = new Map<string, BookSummaryItem[]>()
const bookDetailCache = new Map<string, BookDetailItem>()

export function clearStudyBookCaches(): void {
  bookSummaryCache.clear()
  bookDetailCache.clear()
}

interface OutlineDraftRow {
  id?: string
  title: string
  goal: string
  priority_flag: ChapterPriority
  skipped: boolean
  estimated_minutes: number
  key_concepts: string[]
}

function shouldUseTwoColQuizOptions(options: string[]): boolean {
  if (options.length !== 2 && options.length !== 4) return false
  return options.every((opt) => {
    const plain = (opt || "").replace(/\$[^$]+\$/g, "xx").replace(/[*_`]/g, "").trim()
    return plain.length <= 24 && !plain.includes("\n") && !plain.includes("$$")
  })
}

function formatFlashcardFace(text: string, reveal: boolean): string {
  if (!text) return ""
  return text.replace(/\{\{c\d+::([^}]+?)(?:::[^}]+)?\}\}/g, (_m, ans: string) =>
    reveal ? `**${ans}**` : "`[ ______ ]`",
  )
}

function resolveWritingStyle(raw: unknown): BookWritingStyle {
  const str = typeof raw === "string" ? raw : ""
  if (BOOK_WRITING_STYLE_OPTIONS.some((o) => o.value === str)) {
    return str as BookWritingStyle
  }
  return "follow_personalization"
}

function writingStyleLabel(style: BookWritingStyle): string {
  const found = BOOK_WRITING_STYLE_OPTIONS.find((o) => o.value === style)
  return found ? found.label : "跟随设置"
}

function writingStyleHint(style: BookWritingStyle): string {
  const found = BOOK_WRITING_STYLE_OPTIONS.find((o) => o.value === style)
  return found ? found.hint : ""
}

interface BookEvidence {
  sources: Array<{ id: string; filename: string; version: number; page: number | null; location: string; excerpt: string }>
  gaps: string[]
  selection: string[] | null
}

function ChapterCitations({ notebookId, evidence, references, onOpenSource }: {
  notebookId: string
  evidence?: BookEvidence
  references: string[]
  onOpenSource: StudyBookViewProps["onOpenSource"]
}) {
  const [warning, setWarning] = useState("")
  const open = async (item: BookEvidence["sources"][number]) => {
    try {
      const current = (await listSources(notebookId)).find(s => s.id === item.id)
      if (!current || current.version !== item.version || current.index_status !== "ready") {
        setWarning(item.filename + " 已换版或不可用，无法打开编写时的原文。")
        return
      }
      setWarning("")
      onOpenSource?.(item.id, item.page ?? undefined)
    } catch {
      setWarning("暂时无法核对资料版本，请稍后重试。")
    }
  }
  return <div className="sn-book-source-list sn-book-evidence">
    {warning && <p role="alert">{warning}</p>}
    {evidence?.sources.map((item, i) => (
      <div key={i} style={{ overflowWrap: "anywhere" }}>
        <button type="button" className="sn-forge-link-btn" disabled={!onOpenSource} onClick={() => void open(item)}>
          S{i + 1} · {item.filename} v{item.version} · {item.location}{!item.page && "（无可靠页码，仅打开文件）"}
        </button>
        <p>{item.excerpt}</p>
      </div>
    ))}
    {references.length > 0 && <p>正文标注{!evidence && "（旧版未记录资料版本，无法核对链接）"} · {references.join("、")}</p>}
  </div>
}

export interface StudyBookViewProps {
  notebookId: string
  notebookTitle: string
  refreshNonce?: number
  focusMode?: "create" | "view"
  chapterJump?: { id: string; consume: () => void }
  focusAssetId?: string | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (id: string, title?: string) => void
  onOpenFeedItem?: (item: { id: string; kind: ForgeFeedItem["kind"]; title: string }) => void
  onOpenSource?: (sourceId: string, page?: number) => void
  onOpenConversationById?: (conversationId: string, title?: string) => void
  onAskTutor?: (prompt: string) => void
  onForgeDataChanged?: () => void
  forgeJobs?: readonly ForgeJob[]
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<ForgeJob | void>
}

const ACTIVE_FORGE_JOB_STATES = new Set(["queued", "collecting", "generating", "saving"])

function extractBookModelSelection(config?: Record<string, unknown> | null): ForgeModelSelection | null {
  if (!config || typeof config !== "object") return null
  const provider_kind = typeof config.provider_kind === "string" && config.provider_kind.trim()
    ? (config.provider_kind.trim() as ForgeModelSelection["provider_kind"])
    : undefined
  const provider_id = typeof config.provider_id === "string" && config.provider_id.trim()
    ? config.provider_id.trim()
    : undefined
  const model = typeof config.model === "string" && config.model.trim()
    ? config.model.trim()
    : undefined
  const reasoning_effort = typeof config.reasoning_effort === "string" && config.reasoning_effort.trim()
    ? config.reasoning_effort.trim()
    : undefined
  if (!provider_kind && !provider_id && !model && !reasoning_effort) return null
  const recipient_revision = typeof config.recipient_revision === "string"
    ? config.recipient_revision.trim() || undefined : undefined
  return { provider_kind, provider_id, model, reasoning_effort, recipient_revision }
}

export function StudyBookView({
  notebookId,
  notebookTitle,
  refreshNonce = 0,
  focusMode = "view",
  chapterJump,
  focusAssetId = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onOpenSource,
  onOpenConversationById,
  onForgeDataChanged,
  forgeJobs,
  onStartForgeJob,
}: StudyBookViewProps) {
  let recent: string|null=null
  try { recent=scopedBookStorage("localStorage").getItem("exam.lastBook."+notebookId) } catch { /* optional */ }
  const cachedSummaries = bookSummaryCache.get(notebookId)
  const initialTargetId =
    focusMode === "create"
      ? null
      : (focusAssetId && (!cachedSummaries || cachedSummaries.some((b) => b.id === focusAssetId))
          ? focusAssetId
          : cachedSummaries?.find(b=>b.id===recent)?.id ?? cachedSummaries?.[0]?.id ?? null)
  const initialCachedDetail = initialTargetId ? bookDetailCache.get(initialTargetId) ?? null : null

  const [books, setBooks] = useState<BookSummaryItem[]>(() => cachedSummaries ?? [])
  const [activeBookId, setActiveBookId] = useState<string | null>(() => initialTargetId)
  const [activeBook, setActiveBook] = useState<BookDetailItem | null>(() => initialCachedDetail)
  const [loading, setLoading] = useState(() => !cachedSummaries && focusMode !== "create")
  const [detailLoading, setDetailLoading] = useState(
    () => focusMode !== "create" && Boolean(initialTargetId) && !initialCachedDetail,
  )
  const [loadFailedBookId, setLoadFailedBookId] = useState<string | null>(null)
  const [creatingMode, setCreatingMode] = useState(() =>
    focusMode === "create" ? true : cachedSummaries ? cachedSummaries.length === 0 : false,
  )
  const [editingOutlineMode, setEditingOutlineMode] = useState(false)

  // Track explicit focus transitions separately from silent refreshNonce ticks
  const lastFocusKeyRef = useRef<string>("")
  const lastRefreshNonceRef = useRef(refreshNonce)
  const loadSeqRef = useRef(0)

  const [selectedChapterId, setSelectedChapterId] = useState<string | null>(null)
  const [busyMsg, setBusyMsg] = useState<string | null>(null)
  const [compilingChapterId, setCompilingChapterId] = useState<string | null>(null)
  const [rewritingBlockId, setRewritingBlockId] = useState<string | null>(null)
  const [exportingFormat, setExportingFormat] = useState<"md" | "pdf" | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Direction C Clean Chrome UI Toggles
  // Start with TOC open only when the book pane is wide enough for docked TOC + 780px paper sheet
  const bookRootRef = useRef<HTMLDivElement>(null)
  const tocUserToggledRef = useRef(false)
  const [tocOpen, setTocOpen] = useState(() =>
    typeof window !== "undefined" ? window.innerWidth >= 1640 : false,
  )
  const navigation = useContext(ReadingActions)
  const [savingBookmark, setSavingBookmark] = useState(false)
  const [toolsOpen, setToolsOpen] = useState(false)
  const [stylePopoverOpen, setStylePopoverOpen] = useState(false)
  const [layoutPopoverOpen, setLayoutPopoverOpen] = useState(false)
  const [readerPrefs, setReaderPrefs] = useState<BookReaderPreferences>(() => {
    const prefs=loadBookReaderPrefs()
    return typeof window !== "undefined" && window.matchMedia?.("(pointer:coarse)").matches ? {...prefs,layout:"scroll"} : prefs
  })
  const stageBodyRef = useRef<HTMLDivElement>(null)
  const [stageSize, setStageSize] = useState<{ width: number; height: number }>(() => ({
    width: typeof window !== "undefined" ? Math.max(360, window.innerWidth) : 1200,
    height: typeof window !== "undefined" ? Math.max(420, window.innerHeight - 120) : 720,
  }))
  const [pageTurnNonce, setPageTurnNonce] = useState(0)
  const [jumpToLastPageNonce, setJumpToLastPageNonce] = useState(0)
  const [scrollToBlockRequest, setScrollToBlockRequest] = useState<{
    blockId: string
    nonce: number
  } | null>(null)
  const [ensureEndDockVisibleNonce, setEnsureEndDockVisibleNonce] = useState(0)
  const [pendingGenerateStyle, setPendingGenerateStyle] = useState<BookWritingStyle | null>(null)
  const [switchingStyle, setSwitchingStyle] = useState(false)
  const [savingStyle, setSavingStyle] = useState(false)
  const [openSectionMenuId, setOpenSectionMenuId] = useState<string | null>(null)
  const [openSectionRestyleId, setOpenSectionRestyleId] = useState<string | null>(null)
  const [endPanelTab, setEndPanelTab] = useState<"quiz" | "flashcards" | null>(null)
  const [tocFilter, setTocFilter] = useState<"all" | "doubt">("all")
  const [doubtMemoDraft, setDoubtMemoDraft] = useState("")
  const [savingAllCards, setSavingAllCards] = useState(false)
  const [sourcesOpen, setSourcesOpen] = useState(false)

  // Floating Side Companion Q&A + Save-to-Note Dialog
  const readerScrollRef = useRef<HTMLDivElement>(null)
  const attachChapter = useCallback((el: HTMLDivElement | null) => {
    readerScrollRef.current = el
    return documentPinch(el)
  }, [])
  const [companionCtx, setCompanionCtx] = useState<BookSelectionContext | null>(null)
  const [saveNoteDraft, setSaveNoteDraft] = useState<{
    title: string
    markdown: string
    userQuestion?: string
  } | null>(null)

  // Model & Sources
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelAvailable, setModelAvailable] = useState(false)
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: { available: boolean; label: string }) => {
      setModelSelection(sel)
      setModelAvailable(meta.available)
    },
    [],
  )
  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)

  // Create Form State
  const [titleDraft, setTitleDraft] = useState("")
  const [depthPreset, setDepthPreset] = useState<BookDepthPreset>("standard")
  const [widgetModeDraft, setWidgetModeDraft] = useState<BookWidgetMode>("placeholder")
  const [widgetModeTouched, setWidgetModeTouched] = useState(false)
  const [generatingWidgetKey, setGeneratingWidgetKey] = useState<string | null>(null)
  const [writingStyleDraft, setWritingStyleDraft] = useState<BookWritingStyle>("follow_personalization")
  const [customStyleNoteDraft, setCustomStyleNoteDraft] = useState("")
  const [chapterCountMode, setChapterCountMode] = useState<"auto" | "fixed">("auto")
  const [chapterCountFixed, setChapterCountFixed] = useState(5)
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [focusWeakPoints, setFocusWeakPoints] = useState(false)
  const [extraPrompt, setExtraPrompt] = useState("")

  // Outline Editor State
  const [outlineTitle, setOutlineTitle] = useState("")
  const [outlineSubtitle, setOutlineSubtitle] = useState("")
  const [outlineDepth, setOutlineDepth] = useState<BookDepthPreset>("standard")
  const [outlineStyle, setOutlineStyle] = useState<BookWritingStyle>("follow_personalization")
  const [outlineCustomStyleNote, setOutlineCustomStyleNote] = useState("")
  const [outlineRows, setOutlineRows] = useState<OutlineDraftRow[]>([])
  const [chapterChoice, setChapterChoice] = useState<{ chapter: string; ids: string[] }>()
  const [approvedVersions, setApprovedVersions] = useState("")
  const [outlineSourceIds, setOutlineSourceIds] = useState<string[]>([])
  const [outlineSourcesOpen, setOutlineSourcesOpen] = useState(false)
  const [suggestingGoalRowIdx, setSuggestingGoalRowIdx] = useState<number | "all" | null>(null)
  const [initialCompileMode, setInitialCompileMode] = useState<"first" | "custom" | "all" | "none">("first")
  const [selectedOutlineRowIndices, setSelectedOutlineRowIndices] = useState<number[]>([0])
  const [batchCompileOpen, setBatchCompileOpen] = useState(false)
  const [batchSelectedChapterIds, setBatchSelectedChapterIds] = useState<string[]>([])
  const [pendingOutlineJobId, setPendingOutlineJobId] = useState<string | null>(null)
  const editingOutlineModeRef = useRef(false)
  editingOutlineModeRef.current = editingOutlineMode
  const lastSyncedBookJobProgressRef = useRef<string>("")
  const latestBookJobCreatedAtRef = useRef<string>("")
  const seenFailedBookJobIdsRef = useRef<Set<string>>(new Set())
  const lastOutlineDraftBookIdRef = useRef<string | null>(null)

  const bookPreferredModel = useMemo(
    () => extractBookModelSelection(activeBook?.config),
    [activeBook?.config],
  )
  const effectiveBookModelSelection = useMemo<ForgeModelSelection>(() => {
    if (modelSelection.provider_kind || modelSelection.provider_id || modelSelection.model) {
      return modelSelection
    }
    return bookPreferredModel ?? {}
  }, [bookPreferredModel, modelSelection])

  const activeOutlineJob = useMemo(() => {
    if (!forgeJobs || forgeJobs.length === 0) return null
    if (pendingOutlineJobId) {
      return forgeJobs.find((j) => j.id === pendingOutlineJobId) ?? null
    }
    return (
      forgeJobs.find(
        (j) => j.kind === "study_book_outline" && ACTIVE_FORGE_JOB_STATES.has(j.state),
      ) ?? null
    )
  }, [forgeJobs, pendingOutlineJobId])

  const activeBookCompileJob = useMemo(() => {
    if (!forgeJobs || !activeBook) return null
    return (
      forgeJobs.find(
        (j) =>
          (j.kind === "study_book_compile_all" || j.kind === "study_book_compile_chapter") &&
          ACTIVE_FORGE_JOB_STATES.has(j.state) &&
          (j.target_asset_id === activeBook.id || j.result_id === activeBook.id),
      ) ?? null
    )
  }, [activeBook, forgeJobs])

  // Book Default Style Editor inside Hideable Tools Drawer
  const [defaultStyleDraft, setDefaultStyleDraft] = useState<BookWritingStyle>("follow_personalization")
  const [defaultStyleNoteDraft, setDefaultStyleNoteDraft] = useState("")

  // Interactive Block Local UI State
  const [revealedStepsMap, setRevealedStepsMap] = useState<Record<string, number>>({})
  const [revealedHintMap, setRevealedHintMap] = useState<Record<string, boolean>>({})
  const [revealedAnswerMap, setRevealedAnswerMap] = useState<Record<string, boolean>>({})
  const { instant } = useContext(GradingContext)
  const [picks, setPicks] = useState<Record<string, string>>({})
  const [savingQuiz, setSavingQuiz] = useState(false)
  const [publication, setPublication] = useState(false)
  const [quizFailure, setQuizFailure] = useState<string | null>(null)
  const [flippedCardMap, setFlippedCardMap] = useState<Record<string, boolean>>({})
  const [editingBlock, setEditingBlock] = useState<{
    id: string
    title: string
    markdown: string
    base: { base_revision: number; base_title: string; base_markdown: string }
    conflict?: boolean
  } | null>(null)
  const [noteOpenMap, setNoteOpenMap] = useState<Record<string, boolean>>({})
  const [noteDraftMap, setNoteDraftMap] = useState<Record<string, string>>({})
  const [savingMistakeKey, setSavingMistakeKey] = useState<string | null>(null)
  const [savingCardKey, setSavingCardKey] = useState<string | null>(null)
  const [pendingCompileStyle, setPendingCompileStyle] = useState<BookWritingStyle | null>(null)
  const [isNarrowOutline, setIsNarrowOutline] = useState<boolean>(() =>
    typeof window !== "undefined" ? window.innerWidth <= 640 : false,
  )
  const [expandedOutlineIndices, setExpandedOutlineIndices] = useState<Set<number>>(() => new Set())

  useEffect(() => {
    if (typeof window === "undefined") return
    const update = () => setIsNarrowOutline(window.innerWidth <= 640)
    update()
    window.addEventListener("resize", update)
    return () => window.removeEventListener("resize", update)
  }, [])

  const toggleOutlineRowExpanded = useCallback((idx: number) => {
    setExpandedOutlineIndices((prev) => {
      const next = new Set(prev)
      if (next.has(idx)) next.delete(idx)
      else next.add(idx)
      return next
    })
  }, [])

  const syncOutlineDraft = useCallback((book: BookDetailItem) => {
    const resolvedStyle = resolveWritingStyle(book.config?.writing_style)
    const resolvedNote = String(book.config?.custom_style_note || "")
    setOutlineTitle(book.title)
    setOutlineSubtitle(book.subtitle)
    setOutlineDepth(book.depth_preset)
    setOutlineStyle(resolvedStyle)
    setOutlineCustomStyleNote(resolvedNote)
    setDefaultStyleDraft(resolvedStyle)
    setDefaultStyleNoteDraft(resolvedNote)
    setApprovedVersions("")
    setOutlineSourceIds(book.source_ids ?? [])
    setOutlineRows(
      book.chapters.map((c) => ({
        id: c.id,
        title: c.title,
        goal: c.goal,
        priority_flag: c.priority_flag,
        skipped: c.status === "skipped",
        estimated_minutes: c.estimated_minutes,
        key_concepts: c.key_concepts,
      })),
    )
    if (lastOutlineDraftBookIdRef.current !== book.id) {
      lastOutlineDraftBookIdRef.current = book.id
      setInitialCompileMode("first")
      const firstActiveIdx = book.chapters.findIndex((c) => c.status !== "skipped")
      setSelectedOutlineRowIndices(firstActiveIdx >= 0 ? [firstActiveIdx] : [])
      setOutlineSourcesOpen(false)
      setExpandedOutlineIndices(new Set())
    }
  }, [])

  const applyBookDetail = useCallback(
    (detail: BookDetailItem, opts?: { preserveOutlineDraft?: boolean }) => {
      bookDetailCache.set(detail.id, detail)
      try { scopedBookStorage("localStorage").setItem("exam.lastBook."+notebookId,detail.id) } catch { /* private browsing */ }
      setActiveBook(detail)
      setActiveBookId(detail.id)
      setLoadFailedBookId(null)
      setDetailLoading(false)
      onTargetTitle?.(detail.title)
      // Protect user's unsaved edits when a silent background refresh lands during outline editing!
      const shouldPreserve =
        Boolean(opts?.preserveOutlineDraft) &&
        editingOutlineModeRef.current &&
        lastOutlineDraftBookIdRef.current === detail.id
      if (!shouldPreserve) {
        syncOutlineDraft(detail)
      }
      setSelectedChapterId((prev) => {
        if (prev && detail.chapters.some((c) => c.id === prev)) return prev
        if (
          detail.reader_state.last_chapter_id &&
          detail.chapters.some((c) => c.id === detail.reader_state.last_chapter_id)
        ) {
          return detail.reader_state.last_chapter_id
        }
        return detail.chapters.find((c) => c.status !== "skipped")?.id ?? detail.chapters[0]?.id ?? null
      })
    },
    [onTargetTitle, syncOutlineDraft],
  )

  const markChaptersCompilingOptimistic = useCallback(
    (book: BookDetailItem, targetChapterIds: string[], markAllAsCompiling = false): BookDetailItem => {
      const idSet = new Set(targetChapterIds)
      const firstId = targetChapterIds[0]
      const nextMeta: Record<string, unknown> = { ...(book.meta ?? {}) }
      delete nextMeta.pause_reason
      nextMeta.consecutive_failures = 0
      const updated: BookDetailItem = {
        ...book,
        status: book.status === "paused_error" || book.status === "outline_draft" ? "compiling" : book.status,
        meta: nextMeta,
        chapters: book.chapters.map((c) => {
          if (!idSet.has(c.id)) return c
          const nextStatus: BookDetailItem["chapters"][number]["status"] =
            markAllAsCompiling || c.id === firstId ? "compiling" : c.status === "failed" ? "pending" : c.status
          return {
            ...c,
            status: nextStatus,
            error_message: "",
          }
        }),
      }
      bookDetailCache.set(updated.id, updated)
      setActiveBook(updated)
      return updated
    },
    [],
  )

  const openBookById = useCallback(
    async (bookId: string, opts?: { silent?: boolean }) => {
      const seq = ++loadSeqRef.current
      const cached = bookDetailCache.get(bookId)
      setCreatingMode(false)
      setEditingOutlineMode(false)
      setActiveBookId(bookId)
      setLoadFailedBookId(null)
      if (cached && !(opts?.silent && activeBookId === bookId)) {
        applyBookDetail(cached, { preserveOutlineDraft: opts?.silent })
      } else if (!cached && !opts?.silent) {
        setActiveBook(null)
        setDetailLoading(true)
      }
      try {
        const detail = await getStudyBook(notebookId, bookId)
        if (seq !== loadSeqRef.current) return
        applyBookDetail(detail, { preserveOutlineDraft: opts?.silent })
      } catch (err) {
        if (seq !== loadSeqRef.current) return
        setDetailLoading(false)
        if (!cached) {
          setLoadFailedBookId(bookId)
        }
        setError(err instanceof Error ? err.message : "加载交互式精讲教材失败")
      }
    },
    [activeBookId, applyBookDetail, notebookId],
  )

  const loadBooks = useCallback(
    async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
      const seq = ++loadSeqRef.current
      if (!opts?.silent && !bookSummaryCache.has(notebookId)) {
        setLoading(true)
      }
      if (!opts?.forceCreate && opts?.preferId && !bookDetailCache.has(opts.preferId)) {
        setDetailLoading(true)
        setCreatingMode(false)
      }
      try {
        const list = await listStudyBooks(notebookId)
        if (seq !== loadSeqRef.current) return
        bookSummaryCache.set(notebookId, list)
        setBooks(list)
        if (opts?.forceCreate) {
          setCreatingMode(true)
          setDetailLoading(false)
          return
        }
        const targetId =
          (opts?.preferId && list.some((b) => b.id === opts.preferId) && opts.preferId) ||
          (focusAssetId && list.some((b) => b.id === focusAssetId) && focusAssetId) ||
          (activeBookId && list.some((b) => b.id === activeBookId) && activeBookId) ||
          list[0]?.id ||
          null

        if (targetId) {
          const cached = bookDetailCache.get(targetId)
          setCreatingMode(false)
          setActiveBookId(targetId)
          if (cached) {
            applyBookDetail(cached, { preserveOutlineDraft: opts?.silent })
          } else {
            setDetailLoading(true)
          }
          const detail = await getStudyBook(notebookId, targetId)
          if (seq !== loadSeqRef.current) return
          applyBookDetail(detail, { preserveOutlineDraft: opts?.silent })
        } else {
          setActiveBook(null)
          setActiveBookId(null)
          setDetailLoading(false)
          setCreatingMode(true)
        }
      } catch (err) {
        if (seq !== loadSeqRef.current) return
        setDetailLoading(false)
        const fallbackId = opts?.preferId || focusAssetId || activeBookId
        if (!opts?.forceCreate && fallbackId && !bookDetailCache.has(fallbackId)) {
          setLoadFailedBookId(fallbackId)
        }
        setError(err instanceof Error ? err.message : "加载交互式精讲教材失败")
      } finally {
        if (seq === loadSeqRef.current) {
          setLoading(false)
        }
      }
    },
    [activeBookId, applyBookDetail, focusAssetId, notebookId],
  )

  // Effect 1: React to notebook switch or explicit focus target changes
  useEffect(() => {
    const focusKey = `${notebookId}|${focusMode}|${focusAssetId ?? ""}|${focusNonce}`
    if (lastFocusKeyRef.current === focusKey) return
    lastFocusKeyRef.current = focusKey

    if (focusMode === "create") {
      setCreatingMode(true)
      setEditingOutlineMode(false)
      setCompanionCtx(null)
      void loadBooks({ silent: Boolean(bookSummaryCache.get(notebookId)), forceCreate: true })
      return
    }

    setCreatingMode(false)
    setEditingOutlineMode(false)
    setCompanionCtx(null)
    void loadBooks({
      silent: Boolean(bookSummaryCache.get(notebookId)),
      preferId: focusAssetId || recent,
      forceCreate: false,
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [notebookId, focusAssetId, focusMode, focusNonce])

  // Effect 2: Silent background refresh on refreshNonce — NEVER re-applies forceCreate or boots user out!
  useEffect(() => {
    if (refreshNonce <= 0 || refreshNonce === lastRefreshNonceRef.current) return
    lastRefreshNonceRef.current = refreshNonce
    void loadBooks({
      silent: true,
      preferId: activeBookId ?? focusAssetId ?? recent,
      forceCreate: creatingMode,
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshNonce])

  // Effect 2a: Reset book-scoped transient model override & modal state when switching books
  // so switching from Book A to Book B never leaks Book A's model/effort onto Book B!
  useEffect(() => {
    setModelSelection({})
    setCompilingChapterId(null)
    setBatchCompileOpen(false)
    setError(null)
    lastSyncedBookJobProgressRef.current = ""
    latestBookJobCreatedAtRef.current = ""
  }, [activeBook?.id])

  // Effect 2b: Re-bind pendingOutlineJobId if user navigated away and returned while outline job is still running,
  // and auto-open newly planned outline once background study_book_outline job finishes
  useEffect(() => {
    if (!forgeJobs) return
    if (!pendingOutlineJobId && creatingMode) {
      const runningOutline = forgeJobs.find(
        (j) => j.kind === "study_book_outline" && ACTIVE_FORGE_JOB_STATES.has(j.state),
      )
      if (runningOutline) {
        setPendingOutlineJobId(runningOutline.id)
      }
      return
    }
    if (!pendingOutlineJobId) return
    const job = forgeJobs.find((j) => j.id === pendingOutlineJobId)
    if (!job) return
    if (job.state === "completed" && job.result_id) {
      setPendingOutlineJobId(null)
      setBusyMsg(null)
      setCreatingMode(false)
      setEditingOutlineMode(false)
      setNotice("章节目录已生成！你可以调整顺序、预留空章并勾选首批要编排的章节。")
      onForgeDataChanged?.()
      void openBookById(job.result_id)
      void loadBooks({ silent: true, preferId: job.result_id })
    } else if (job.state === "failed") {
      setPendingOutlineJobId(null)
      setBusyMsg(null)
      setError(job.error_message || "生成章节目录失败")
    } else if (job.state === "cancelled") {
      setPendingOutlineJobId(null)
      setBusyMsg(null)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [creatingMode, forgeJobs, pendingOutlineJobId])

  // Effect 2c: Live-refresh book chapters whenever a background compile job starts, progresses, or terminates
  useEffect(() => {
    if (!activeBook || !forgeJobs) return
    const matching = forgeJobs.filter(
      (j) =>
        (j.kind === "study_book_compile_all" || j.kind === "study_book_compile_chapter") &&
        (j.target_asset_id === activeBook.id || j.result_id === activeBook.id),
    )
    if (matching.length === 0) return
    const latest = matching[0]
    const sig = `${latest.id}:${latest.state}:${latest.result_count ?? 0}`
    if (lastSyncedBookJobProgressRef.current === sig) return
    const prevSig = lastSyncedBookJobProgressRef.current
    lastSyncedBookJobProgressRef.current = sig
    const isOlderThanSeen =
      Boolean(latestBookJobCreatedAtRef.current) &&
      Boolean(latest.created_at) &&
      latest.created_at < latestBookJobCreatedAtRef.current
    if (latest.created_at && latest.created_at >= latestBookJobCreatedAtRef.current) {
      latestBookJobCreatedAtRef.current = latest.created_at
    }
    // Avoid redundant fetch / stale error toast on initial mount when seeing an already-finished historical job
    if (!prevSig && !ACTIVE_FORGE_JOB_STATES.has(latest.state)) {
      if (latest.state === "failed") {
        seenFailedBookJobIdsRef.current.add(latest.id)
      }
      return
    }
    // Never regress onto an older failed job if the user dismissed a newer completed job card
    if (isOlderThanSeen && !ACTIVE_FORGE_JOB_STATES.has(latest.state)) {
      return
    }

    if (ACTIVE_FORGE_JOB_STATES.has(latest.state)) {
      // Clear stale top-level failure alert as soon as a new compile/retry job begins
      setError(null)
      // Refresh on every state/progress transition so jobs started outside this view
      // (e.g. right-side Studio "重试") pull the backend 'compiling' chapter status promptly.
      void openBookById(activeBook.id, { silent: true })
      return
    }

    if (
      latest.state === "completed" ||
      latest.state === "failed" ||
      latest.state === "cancelled"
    ) {
      setCompilingChapterId(null)
      // The feed may have counted this chapter while its saved draft was hidden.
      if (latest.state !== "completed" && activeBook.chapters.some((ch) => ch.status === "compiling" && ch.blocks.length)) {
        onForgeDataChanged?.()
      }
      if (latest.state === "completed") {
        setError(null)
      } else if (
        latest.state === "failed" &&
        latest.error_message &&
        !seenFailedBookJobIdsRef.current.has(latest.id)
      ) {
        seenFailedBookJobIdsRef.current.add(latest.id)
        setError(latest.error_message)
      }
      void openBookById(activeBook.id, { silent: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeBook?.id, forgeJobs])

  // Auto-sync initial docked TOC visibility with actual center pane width (unless user manually toggled)
  useEffect(() => {
    const el = bookRootRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const ro = new ResizeObserver((entries) => {
      if (tocUserToggledRef.current) return
      const w = entries[0]?.contentRect.width ?? 0
      if (w > 0) {
        setTocOpen(w >= 1040)
      }
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // Reset chapter-scoped transient UI when switching chapters (end panel strictly collapsed by default!)
  useEffect(() => {
    setOpenSectionMenuId(null)
    setOpenSectionRestyleId(null)
    setEndPanelTab(null)
    setSourcesOpen(false)
    setStylePopoverOpen(false)
    setLayoutPopoverOpen(false)
    setPendingCompileStyle(null)
  }, [selectedChapterId, activeBook?.id])

  const updateReaderPrefs = useCallback((patch: Partial<BookReaderPreferences>) => {
    setReaderPrefs((prev) => {
      const next: BookReaderPreferences = { ...prev, ...patch }
      saveBookReaderPrefs(next)
      return next
    })
  }, [])

  const handleChangeReadingLayout = useCallback(
    (layout: BookReadingLayout) => updateReaderPrefs({ layout }),
    [updateReaderPrefs],
  )
  const handleChangeTurnEffect = useCallback(
    (effect: BookTurnEffect) => updateReaderPrefs({ effect }),
    [updateReaderPrefs],
  )
  const handleChangeTurnSpeed = useCallback(
    (speed: BookTurnSpeed) => updateReaderPrefs({ speed }),
    [updateReaderPrefs],
  )

  const effectiveLayout = useMemo(
    () => resolveEffectiveBookLayout(readerPrefs.layout, stageSize.width),
    [readerPrefs.layout, stageSize.width],
  )

  const activeChapter: BookChapterItem | null = useMemo(() => {
    if (!activeBook) return null
    return (
      activeBook.chapters.find((c) => c.id === selectedChapterId) ??
      activeBook.chapters.find((c) => c.status !== "skipped") ??
      activeBook.chapters[0] ??
      null
    )
  }, [activeBook, selectedChapterId])

  useEffect(() => {
    if (!activeBook || !activeChapter) {
      setDoubtMemoDraft("")
      return
    }
    const existing = activeBook.reader_state.chapter_doubts?.[activeChapter.id]
    setDoubtMemoDraft(typeof existing === "string" ? existing : "")
  }, [activeBook, activeChapter])

  const bookProgress = useMemo(() => {
    if (!activeBook) {
      return { activeTotal: 0, ready: 0, completed: 0, doubtful: 0, doubtOnly: 0, pending: 0 }
    }
    const activeChs = activeBook.chapters.filter((c) => c.status !== "skipped")
    const ready = activeChs.filter((c) => c.status === "ready").length
    const completedSet = new Set(activeBook.reader_state.completed_chapters || [])
    const doubtMap = activeBook.reader_state.chapter_doubts || {}
    const completed = activeChs.filter((c) => completedSet.has(c.id)).length
    const doubtful = activeChs.filter((c) => Object.prototype.hasOwnProperty.call(doubtMap, c.id)).length
    const doubtOnly = activeChs.filter(
      (c) => Object.prototype.hasOwnProperty.call(doubtMap, c.id) && !completedSet.has(c.id),
    ).length
    const pending = activeChs.filter((c) => c.status === "pending" || c.status === "failed").length
    return { activeTotal: activeChs.length, ready, completed, doubtful, doubtOnly, pending }
  }, [activeBook])

  const bookDefaultStyle: BookWritingStyle = resolveWritingStyle(activeBook?.config?.writing_style)
  const activeChapterStyle: BookWritingStyle = useMemo(() => {
    if (!activeBook || !activeChapter) return bookDefaultStyle
    const chStyles = (activeBook.meta?.chapter_styles as Record<string, string> | undefined) ?? {}
    return chStyles[activeChapter.id] ? resolveWritingStyle(chStyles[activeChapter.id]) : bookDefaultStyle
  }, [activeBook, activeChapter, bookDefaultStyle])

  const activeChapterVariants: BookChapterStyleVariantSummary[] = useMemo(() => {
    if (!activeBook || !activeChapter || activeChapter.status !== "ready") return []
    const availMap =
      (activeBook.meta?.chapter_available_styles as
        | Record<string, BookChapterStyleVariantSummary[]>
        | undefined) ?? {}
    const rawList = availMap[activeChapter.id] ?? []
    const byStyle = new Map<BookWritingStyle, BookChapterStyleVariantSummary>()
    for (const item of rawList) {
      if (!item || !item.style) continue
      const norm = resolveWritingStyle(item.style)
      byStyle.set(norm, { ...item, style: norm })
    }
    if (!byStyle.has(activeChapterStyle)) {
      byStyle.set(activeChapterStyle, {
        style: activeChapterStyle,
        compiled_model: activeChapter.compiled_model || "",
        updated_at: activeChapter.updated_at || "",
      })
    }
    return Array.from(byStyle.values())
  }, [activeBook, activeChapter, activeChapterStyle])

  const activeChapterVariantSet = useMemo(
    () => new Set(activeChapterVariants.map((v) => v.style)),
    [activeChapterVariants],
  )

  const knownVersions = activeBook?.meta?.source_versions as Record<string, number> | undefined
  const selectedVersions = Object.fromEntries(sources.filter(s => outlineSourceIds.includes(s.id)).map(s => [s.id, s.version]))
  const changedFiles = sources.filter(s => outlineSourceIds.includes(s.id) && activeBook?.source_ids.includes(s.id)
    && knownVersions?.[s.id] !== s.version)
  const approvalKey = JSON.stringify(selectedVersions)
  const chapterIds = chapterChoice && chapterChoice.chapter === activeChapter?.id ? chapterChoice.ids : undefined

  const chapterEvidence = activeChapter
    ? (activeBook?.meta?.chapter_evidence as Record<string, BookEvidence> | undefined)?.[activeChapter.id]
    : undefined
  const chapterSourceRefs = useMemo(() => {
    if (!activeChapter) return []
    const seen = new Set<string>()
    for (const blk of activeChapter.blocks) {
      if (blk.block_type === "looseleaf_ref") continue
      for (const r of blk.source_refs || []) {
        if (r && r.trim()) seen.add(r.trim())
      }
    }
    return Array.from(seen)
  }, [activeChapter])

  const evidenceCount = chapterEvidence?.sources.length || chapterSourceRefs.length
  const nonSkippedChapters = useMemo(
    () => (activeBook ? activeBook.chapters.filter((c) => c.status !== "skipped") : []),
    [activeBook],
  )
  const activeChapterNavIdx = activeChapter
    ? nonSkippedChapters.findIndex((c) => c.id === activeChapter.id)
    : -1
  const prevChapter = activeChapterNavIdx > 0 ? nonSkippedChapters[activeChapterNavIdx - 1] : null
  const nextChapter =
    activeChapterNavIdx >= 0 && activeChapterNavIdx < nonSkippedChapters.length - 1
      ? nonSkippedChapters[activeChapterNavIdx + 1]
      : null

  // ---------- Handlers ----------

  const handleSelectChapter = (chapterId: string, opts?: { jumpToLastPage?: boolean }) => {
    if (!activeBook) return
    if (opts?.jumpToLastPage) {
      setJumpToLastPageNonce((n) => n + 1)
    }
    setSelectedChapterId(chapterId)
    setError(null)
    setCompanionCtx(null)
    setStylePopoverOpen(false)
    setLayoutPopoverOpen(false)
    setPendingGenerateStyle(null)
    setOpenSectionMenuId(null)
    setOpenSectionRestyleId(null)
    if (bookRootRef.current && bookRootRef.current.clientWidth < 1040) {
      setTocOpen(false)
    }
    if (readerScrollRef.current) readerScrollRef.current.scrollTop = 0
    void patchStudyBookReaderState(notebookId, activeBook.id, { last_chapter_id: chapterId })
  }

  useEffect(() => {
    if (!chapterJump || !activeBook || activeBook.id !== focusAssetId || detailLoading) return
    if (activeBook.chapters.some(c => c.id === chapterJump.id)) handleSelectChapter(chapterJump.id)
    chapterJump.consume()
  }, [chapterJump, activeBook, focusAssetId, detailLoading])

  const handleGenerateOutline = async () => {
    if (!modelAvailable || busyMsg || activeOutlineJob) return
    const payload = {
      title: titleDraft.trim() || undefined,
      depth_preset: depthPreset,
      writing_style: writingStyleDraft,
      custom_style_note: customStyleNoteDraft.trim() || undefined,
      ...(widgetModeTouched ? { widget_mode: widgetModeDraft } : {}),
      chapter_count_hint: chapterCountMode === "fixed" ? chapterCountFixed : null,
      source_ids: allowFreeGen ? [] : selectedSourceIds,
      source_versions: allowFreeGen ? {} : Object.fromEntries(
        sources.filter(s => selectedSourceIds.includes(s.id)).map(s => [s.id, s.version]),
      ),
      extra_prompt: extraPrompt.trim(),
      allow_free_generation: allowFreeGen,
      focus_weak_points: focusWeakPoints,
      ...modelSelection,
    }
    setError(null)
    setNotice(null)
    if (onStartForgeJob) {
      setBusyMsg("正在提交教材目录规划任务…")
      try {
        const jobTitle = titleDraft.trim()
          ? `精讲教材目录 · ${titleDraft.trim()}`
          : `精讲教材目录 · ${notebookTitle}`
        const createdJob = await onStartForgeJob("study_book_outline", jobTitle, payload)
        if (createdJob?.id) {
          setPendingOutlineJobId(createdJob.id)
        }
        setNotice("已提交章节目录规划任务，你可以在右侧制作进度栏实时查看进度，完成后将自动打开目录审阅。")
      } catch (err) {
        setError(err instanceof Error ? err.message : "提交目录规划失败")
      } finally {
        setBusyMsg(null)
      }
      return
    }
    setBusyMsg("正在通读课程资料并规划章节目录…")
    try {
      const created = await createStudyBookOutline(notebookId, payload)
      applyBookDetail(created)
      setCreatingMode(false)
      setEditingOutlineMode(false)
      setNotice("章节目录已生成！你可以先删减、调序、预留空章并勾选首批要编排的章节。")
      onForgeDataChanged?.()
      await loadBooks({ silent: true, preferId: created.id })
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成章节目录失败")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleSaveOutline = async (): Promise<BookDetailItem | null> => {
    if (!activeBook || busyMsg) return null
    const cleanRows = outlineRows.filter((r) => r.title.trim())
    if (cleanRows.length === 0) {
      setError("请至少保留 1 个有效章节。")
      return null
    }
    if (changedFiles.length && approvedVersions !== approvalKey) {
      setOutlineSourcesOpen(true)
      setError("资料已换版或缺少版本记录，请核对当前版本或取消勾选后再保存。")
      return null
    }
    setBusyMsg("正在保存章节目录调整…")
    setError(null)
    try {
      const updated = await updateStudyBookOutline(notebookId, activeBook.id, {
        title: outlineTitle.trim() || activeBook.title,
        subtitle: outlineSubtitle.trim(),
        depth_preset: outlineDepth,
        writing_style: outlineStyle,
        custom_style_note: outlineCustomStyleNote.trim(),
        source_ids: outlineSourceIds,
        source_versions: selectedVersions,
        chapters: cleanRows.map((r) => ({
          id: r.id,
          title: r.title.trim(),
          goal: r.goal.trim(),
          priority_flag: r.priority_flag,
          skipped: r.skipped,
          estimated_minutes: Math.max(3, Math.min(60, Number(r.estimated_minutes) || 10)),
          key_concepts: r.key_concepts,
        })),
      })
      applyBookDetail(updated)
      onForgeDataChanged?.()
      return updated
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存章节目录失败")
      return null
    } finally {
      setBusyMsg(null)
    }
  }

  const handleSuggestChapterGoals = async (targetRowIndices: number[]) => {
    if (!activeBook || suggestingGoalRowIdx !== null) return
    const validInputs = targetRowIndices
      .map((rowIdx) => ({ rowIdx, row: outlineRows[rowIdx] }))
      .filter(({ row }) => Boolean(row && row.title.trim()))
    if (validInputs.length === 0) {
      setError("请先填写章节标题，再让 AI 补全本章学习目标。")
      return
    }
    setSuggestingGoalRowIdx(targetRowIndices.length === 1 ? targetRowIndices[0] : "all")
    setError(null)
    try {
      const res = await suggestStudyBookChapterGoals(notebookId, activeBook.id, {
        book_title: outlineTitle.trim() || activeBook.title,
        outline_titles: outlineRows.map((r) => r.title.trim()).filter(Boolean),
        chapters: validInputs.map(({ rowIdx, row }) => ({
          index: rowIdx + 1,
          title: row.title.trim(),
          hint: row.goal.trim(),
        })),
        ...effectiveBookModelSelection,
      })
      const byIndex = new Map(res.items.map((it) => [it.index, it]))
      setOutlineRows((prev) =>
        prev.map((row, idx) => {
          const sug = byIndex.get(idx + 1)
          if (!sug) return row
          return {
            ...row,
            goal: sug.goal || row.goal,
            key_concepts: sug.key_concepts.length > 0 ? sug.key_concepts : row.key_concepts,
            estimated_minutes: sug.estimated_minutes || row.estimated_minutes,
          }
        }),
      )
      setNotice(`已由 AI 自动补全 ${res.items.length} 个章节的学习目标与核心概念，可继续微调后保存。`)
    } catch (err) {
      setError(err instanceof Error ? err.message : "AI 补全章节目标失败")
    } finally {
      setSuggestingGoalRowIdx(null)
    }
  }

  const handleConfirmOutlineAndCompile = async () => {
    if (!activeBook || busyMsg || activeBookCompileJob) return
    const saved = await handleSaveOutline()
    if (!saved) return

    const activeChapters = saved.chapters.filter((c) => c.status !== "skipped")
    let chosenIds: string[] = []
    if (initialCompileMode === "none") {
      chosenIds = []
    } else if (initialCompileMode === "all") {
      chosenIds = activeChapters.filter((c) => c.status !== "ready").map((c) => c.id)
    } else if (initialCompileMode === "custom") {
      const selectedIdxSet = new Set(selectedOutlineRowIndices)
      // Align with cleanRows order saved on backend
      const cleanOrigIndices: number[] = []
      outlineRows.forEach((r, origIdx) => {
        if (r.title.trim()) cleanOrigIndices.push(origIdx)
      })
      chosenIds = saved.chapters
        .filter((c, savedIdx) => {
          const origIdx = cleanOrigIndices[savedIdx]
          return selectedIdxSet.has(origIdx) && c.status !== "skipped" && c.status !== "ready"
        })
        .map((c) => c.id)
      if (chosenIds.length === 0) {
        setError("请至少勾选 1 个未跳过、待编排的章节，或改选「仅保存目录暂不编」。")
        return
      }
    } else {
      // "first": compile first non-skipped chapter
      const firstCh = activeChapters[0]
      chosenIds = firstCh ? [firstCh.id] : []
    }

    setError(null)
    setNotice(null)

    if (chosenIds.length === 0) {
      setBusyMsg("正在确认目录骨架…")
      try {
        const confirmed = await confirmStudyBookOutline(notebookId, saved.id, {
          compile_first_chapter: false,
          ...effectiveBookModelSelection,
        })
        applyBookDetail(confirmed)
        setEditingOutlineMode(false)
        setNotice("章节目录已确认！所有章节已就位，点开任意一章即可按需编排，或稍后使用「批量编排章节」。")
        onForgeDataChanged?.()
      } catch (err) {
        setError(err instanceof Error ? err.message : "确认目录失败")
      } finally {
        setBusyMsg(null)
      }
      return
    }

    if (onStartForgeJob) {
      try {
        const label =
          chosenIds.length === 1
            ? `编排第 ${saved.chapters.find((c) => c.id === chosenIds[0])?.chapter_index ?? 1} 章 · ${saved.title}`
            : `批量编排 ${chosenIds.length} 章 · ${saved.title}`
        await onStartForgeJob("study_book_compile_all", label, {
          book_id: saved.id,
          chapter_ids: chosenIds,
          confirm_outline: true,
          retry_failed: true,
          ...effectiveBookModelSelection,
        })
        // Immediately enter reading workspace so user can watch TOC progress & read each chapter as soon as it finishes!
        const activeBookPreview: BookDetailItem = { ...saved, status: "active" }
        applyBookDetail(activeBookPreview)
        setSelectedChapterId(chosenIds[0])
        setEditingOutlineMode(false)
        setNotice(
          chosenIds.length === 1
            ? "已提交第 1 章编排任务，你可以在右侧制作进度栏实时查看进度。"
            : `已提交 ${chosenIds.length} 个选定章节的后台编排任务（内置连续失败熔断保护），右侧可看实时进度，每编完一章即可立刻阅读！`,
        )
        onForgeDataChanged?.()
      } catch (err) {
        setError(err instanceof Error ? err.message : "提交编排任务失败")
      }
      return
    }

    setBusyMsg(
      chosenIds.length === 1
        ? "已确认目录！正在按选定风格编排第 1 章正文…"
        : `已确认目录！正在依次编排选定的 ${chosenIds.length} 个章节…`,
    )
    try {
      const compiled = await confirmStudyBookOutline(notebookId, saved.id, {
        compile_first_chapter: true,
        chapter_ids: chosenIds,
        ...effectiveBookModelSelection,
      })
      applyBookDetail(compiled)
      setEditingOutlineMode(false)
      setNotice(
        chosenIds.length === 1
          ? "第 1 章已编排完成！后续章节点击目录按需编排，或使用「批量编排章节」。"
          : `已编排完成选定的 ${chosenIds.length} 个章节！`,
      )
      onForgeDataChanged?.()
      await loadBooks({ silent: true, preferId: compiled.id })
    } catch (err) {
      setError(err instanceof Error ? err.message : "编排章节失败")
    } finally {
      setBusyMsg(null)
    }
  }

  const handleUpdateBookDefaultStyle = async () => {
    if (!activeBook || savingStyle) return
    setSavingStyle(true)
    setError(null)
    try {
      const updated = await updateStudyBookConfig(notebookId, activeBook.id, {
        writing_style: defaultStyleDraft,
        custom_style_note: defaultStyleNoteDraft.trim(),
      })
      applyBookDetail(updated)
      setNotice(
        `后续未编章节默认风格已更新为「${writingStyleLabel(defaultStyleDraft)}」（已编章节正文保持原样）。`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新默认风格失败")
    } finally {
      setSavingStyle(false)
    }
  }

  const handleSwitchChapterStyleVariant = async (
    chapterId: string,
    targetStyle: BookWritingStyle,
  ) => {
    if (!activeBook || switchingStyle || compilingChapterId) return
    setSwitchingStyle(true)
    setStylePopoverOpen(false)
    setPendingGenerateStyle(null)
    setError(null)
    try {
      const updated = await switchStudyBookChapterStyle(notebookId, activeBook.id, chapterId, {
        writing_style: targetStyle,
      })
      applyBookDetail(updated)
      setNotice(`已切换至本章「${writingStyleLabel(targetStyle)}」版本（原版与个人批注均已保留）。`)
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换本章风格版本失败")
    } finally {
      setSwitchingStyle(false)
    }
  }

  const handleCompileChapter = async (
    chapterId: string,
    force = false,
    styleOverride?: BookWritingStyle,
    saveAsDefault = false,
  ) => {
    if (!activeBook || compilingChapterId || activeBookCompileJob) return
    const override = chapterId === activeChapter?.id ? chapterIds : undefined
    if (override && !override.length) {
      setError("请至少选择一份本章资料，或恢复自动取材。")
      return
    }
    const prevBookSnapshot = activeBook
    const targetChapter = activeBook.chapters.find((c) => c.id === chapterId)
    const hadReadyContent = Boolean(targetChapter && targetChapter.status === "ready" && targetChapter.blocks.length > 0)
    setCompilingChapterId(chapterId)
    setStylePopoverOpen(false)
    setPendingGenerateStyle(null)
    setError(null)
    setNotice(null)
    if (!hadReadyContent) {
      markChaptersCompilingOptimistic(activeBook, [chapterId], true)
    }

    if (onStartForgeJob) {
      try {
        const chLabel = targetChapter
          ? `第 ${targetChapter.chapter_index} 章《${targetChapter.title}》`
          : "教材章节"
        await onStartForgeJob("study_book_compile_chapter", `编排${chLabel} · ${activeBook.title}`, {
          book_id: activeBook.id,
          chapter_id: chapterId,
          source_ids: override,
          force,
          writing_style: styleOverride,
          save_as_book_default: saveAsDefault,
          ...effectiveBookModelSelection,
        })
        setNotice(`已提交${chLabel}编排任务，你可以在右侧制作进度栏查看实时进度。`)
        return
      } catch (err) {
        bookDetailCache.set(prevBookSnapshot.id, prevBookSnapshot)
        setActiveBook(prevBookSnapshot)
        setError(err instanceof Error ? err.message : "提交章节编排任务失败")
        setCompilingChapterId(null)
        return
      }
    }

    try {
      const updated = await compileStudyBookChapter(notebookId, activeBook.id, chapterId, {
        source_ids: override,
        force,
        writing_style: styleOverride,
        save_as_book_default: saveAsDefault,
        ...effectiveBookModelSelection,
      })
      applyBookDetail(updated)
      setSelectedChapterId(chapterId)
      const label = styleOverride ? writingStyleLabel(styleOverride) : writingStyleLabel(bookDefaultStyle)
      setNotice(
        hadReadyContent
          ? `本章「${label}」版本已编排完成！原有风格版本已自动保留，可在顶栏随时切回对照。`
          : `本章（${label}）正文已编排完成！`,
      )
      onForgeDataChanged?.()
      await loadBooks({ silent: true, preferId: updated.id })
    } catch (err) {
      setError(err instanceof Error ? err.message : "章节编排失败")
      await loadBooks({ silent: true, preferId: activeBook.id })
    } finally {
      setCompilingChapterId(null)
    }
  }

  const handleOpenBatchCompileModal = () => {
    if (!activeBook) return
    const defaultIds = activeBook.chapters
      .filter((c) => c.status === "pending" || c.status === "failed")
      .map((c) => c.id)
    setBatchSelectedChapterIds(defaultIds)
    setBatchCompileOpen(true)
  }

  const handleStartBatchCompile = async (chosenIds?: string[]) => {
    if (!activeBook || busyMsg || activeBookCompileJob) return
    const targetIds =
      chosenIds ??
      (batchSelectedChapterIds.length > 0
        ? batchSelectedChapterIds
        : activeBook.chapters
            .filter((c) => c.status === "pending" || c.status === "failed")
            .map((c) => c.id))
    if (targetIds.length === 0) {
      setError("请至少勾选 1 个待编排章节。")
      return
    }
    const prevBookSnapshot = activeBook
    setBatchCompileOpen(false)
    setError(null)
    setNotice(null)
    markChaptersCompilingOptimistic(activeBook, targetIds, false)
    if (onStartForgeJob) {
      try {
        await onStartForgeJob(
          "study_book_compile_all",
          `批量编排 ${targetIds.length} 章 · ${activeBook.title}`,
          {
            book_id: activeBook.id,
            chapter_ids: targetIds,
            retry_failed: true,
            ...effectiveBookModelSelection,
          },
        )
        setNotice(
          `已提交 ${targetIds.length} 个章节的后台逐章编排任务（沿用本书模型与推理档位，内置连续失败熔断保护），右侧可查看实时进度，每编完一章即可立刻点开阅读！`,
        )
      } catch (err) {
        bookDetailCache.set(prevBookSnapshot.id, prevBookSnapshot)
        setActiveBook(prevBookSnapshot)
        setError(err instanceof Error ? err.message : "提交后台编排失败")
      }
      return
    }
    setBusyMsg(`正在逐章编排选定的 ${targetIds.length} 个章节…`)
    try {
      const updated = await compileAllStudyBookChapters(notebookId, activeBook.id, {
        chapter_ids: targetIds,
        retry_failed: true,
        ...effectiveBookModelSelection,
      })
      applyBookDetail(updated)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "编排剩余章节失败")
      await loadBooks({ silent: true, preferId: activeBook.id })
    } finally {
      setBusyMsg(null)
    }
  }

  const handleRewriteBlock = async (
    block: BookBlockItem,
    preset: BlockRewritePreset,
    styleOverride?: BookWritingStyle,
  ) => {
    if (!activeBook || !activeChapter || rewritingBlockId) return
    setRewritingBlockId(block.id)
    setOpenSectionMenuId(null)
    setOpenSectionRestyleId(null)
    setError(null)
    setNotice(null)
    try {
      const targetStyle = styleOverride ?? activeChapterStyle
      const updated = await rewriteStudyBookBlock(
        notebookId,
        activeBook.id,
        activeChapter.id,
        block.id,
        {
          preset,
          writing_style: targetStyle,
          ...effectiveBookModelSelection,
        },
      )
      applyBookDetail(updated)
      setNotice(
        styleOverride
          ? `已按「${writingStyleLabel(styleOverride)}」重写本节「${block.title}」，个人批注已完整保留。`
          : `已重新编写「${block.title}」，你的个人批注与阅读进度已完整保留。`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "整节改写失败")
      if (err instanceof Error && "status" in err && err.status === 409) {
        await openBookById(activeBook.id, { silent: true })
      }
    } finally {
      setRewritingBlockId(null)
    }
  }

  const handleSaveManualBlockEdit = async () => {
    if (!activeBook || !activeChapter || !editingBlock) return
    const targetBlock = activeChapter.blocks.find((b) => b.id === editingBlock.id)
    if (!targetBlock) return
    setRewritingBlockId(editingBlock.id)
    setError(null)
    setNotice(null)
    try {
      const field = targetBlock.block_type === "worked_example" ? "problem_markdown" : "markdown"
      const updated = await updateStudyBookBlockManual(
        notebookId,
        activeBook.id,
        activeChapter.id,
        editingBlock.id,
        {
          ...editingBlock.base,
          title: editingBlock.title.trim() || editingBlock.base.base_title,
          content: { [field]: editingBlock.markdown },
        },
      )
      applyBookDetail(updated)
      setEditingBlock(null)
      setNotice("已保存你的手动修改。")
      // Another window may have started a recompile since we opened the editor.
      // Discover its job so this reader also refreshes when it finishes.
      if (updated.chapters.some((ch) => ch.id === activeChapter.id && ch.status === "compiling")) {
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存修改失败")
      if (err instanceof Error && "status" in err && err.status === 409) {
        setEditingBlock((draft) => draft?.id === editingBlock.id ? { ...draft, conflict: true } : draft)
      }
    } finally {
      setRewritingBlockId(null)
    }
  }

  const handleToggleChapterComplete = async (chapterId: string) => {
    if (!activeBook) return
    const cur = new Set(activeBook.reader_state.completed_chapters || [])
    if (cur.has(chapterId)) cur.delete(chapterId)
    else cur.add(chapterId)
    const nextList = Array.from(cur)
    try {
      const saved = await patchStudyBookReaderState(notebookId, activeBook.id, {
        completed_chapters: nextList,
      })
      const synced = { ...activeBook, reader_state: saved }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
    } catch {
      // ignore transient state error
    }
  }

  const handleToggleChapterDoubt = async (chapterId: string) => {
    if (!activeBook) return
    const doubts = activeBook.reader_state.chapter_doubts || {}
    const isCurrentlyDoubtful = Object.prototype.hasOwnProperty.call(doubts, chapterId)
    const nextValue = isCurrentlyDoubtful ? null : doubtMemoDraft.trim()
    try {
      const saved = await patchStudyBookReaderState(notebookId, activeBook.id, {
        chapter_doubts: { [chapterId]: nextValue },
      })
      const synced = { ...activeBook, reader_state: saved }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
      if (isCurrentlyDoubtful) {
        setDoubtMemoDraft("")
      }
    } catch {
      // ignore transient state error
    }
  }

  const handleSaveChapterDoubtMemo = async (chapterId: string) => {
    if (!activeBook) return
    try {
      const saved = await patchStudyBookReaderState(notebookId, activeBook.id, {
        chapter_doubts: { [chapterId]: doubtMemoDraft.trim() },
      })
      const synced = { ...activeBook, reader_state: saved }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
      setNotice("已保存本章疑问备忘。")
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存疑问备忘失败")
    }
  }

  const handleAnswerQuiz = async (
    blockId: string,
    questionId: string,
    selected: string,
    isCorrect?: boolean,
  ) => {
    if (!activeBook || savingQuiz) return
    const retry = document.activeElement
    setSavingQuiz(true)
    setQuizFailure(null)
    setError(null)
    const key = `${blockId}:${questionId}`
    const nextEntry = { selected, is_correct: isCorrect, revealed: true }
    try {
      const saved = await patchStudyBookReaderState(notebookId, activeBook.id, {
        quiz_answers: { [key]: nextEntry },
      })
      setActiveBook(prev => {
        if (!prev || prev.id !== activeBook.id) return prev
        const synced = { ...prev, reader_state: { ...prev.reader_state, quiz_answers: saved.quiz_answers } }
        bookDetailCache.set(synced.id, synced)
        return synced
      })
    } catch {
      bookDetailCache.delete(activeBook.id)
      setQuizFailure(activeBook.id + ":" + key)
      requestAnimationFrame(() => {
        if (!(retry instanceof HTMLButtonElement) || !retry.isConnected) return
        retry.focus({ preventScroll: true })
        retry.scrollIntoView({ block: "nearest", inline: "nearest" })
      })
    } finally {
      if (effectiveLayout !== "scroll") setEnsureEndDockVisibleNonce(n => n + 1)
      setSavingQuiz(false)
    }
  }

  const handleManualSaveMistake = async (
    blockId: string,
    questionId: string,
    userAnswer: string,
    isCorrect?: boolean,
  ) => {
    if (!activeBook) return
    const key = `${blockId}:${questionId}`
    setSavingMistakeKey(key)
    setError(null)
    const saveAsGood = isCorrect === true
    try {
      const res = await saveStudyBookMistake(notebookId, activeBook.id, blockId, {
        question_id: questionId,
        user_answer: userAnswer,
        ...(typeof isCorrect === "boolean" ? { is_correct: isCorrect } : {}),
        save_as: saveAsGood ? "good" : "mistake",
      })
      const synced: BookDetailItem = {
        ...activeBook,
        reader_state: {
          ...activeBook.reader_state,
          saved_mistakes: res.saved_mistakes,
        },
      }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
      const isGood = res.as_good ?? saveAsGood
      setNotice(
        res.added
          ? isGood
            ? "已作为好题收藏到错题本（不计答错）！"
            : "已手动加入本课错题本！"
          : isGood
            ? "这道好题已在你的收藏中。"
            : "这道题已在你的错题本中。",
      )
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "加入错题本失败")
    } finally {
      setSavingMistakeKey(null)
    }
  }

  const handleManualSaveFlashcard = async (blockId: string, cardId: string) => {
    if (!activeBook) return
    const key = `${blockId}:${cardId}`
    setSavingCardKey(key)
    setError(null)
    try {
      const res = await saveStudyBookFlashcard(notebookId, activeBook.id, blockId, {
        card_id: cardId,
      })
      const synced: BookDetailItem = {
        ...activeBook,
        reader_state: {
          ...activeBook.reader_state,
          saved_flashcards: res.saved_flashcards,
        },
      }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
      setNotice(res.added ? "已加入本课 FSRS 闪卡盒！" : "这张记忆卡已在你的闪卡盒中。")
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "加入闪卡盒失败")
    } finally {
      setSavingCardKey(null)
    }
  }

  const saveChapter = async () => {
    if (!activeChapter || !activeBook || savingBookmark) return
    const title = `第 ${activeChapter.chapter_index} 章 · ${activeChapter.title}`.slice(0, 120)
    const source = `《${activeBook.title}》`
    const introduction = activeChapter.blocks.find(b => b.block_type === "intro")
    const opening = String(activeChapter.blocks.find(b => b.content?.markdown)?.content.markdown ?? "")
      .split(/\n\s*\n/).find(paragraph => paragraph.trim() && !/^\s*(?:```|~~~)/.test(paragraph))
    const excerpt = String(introduction?.content?.summary_markdown || activeChapter.goal || opening || title)
      .trim().slice(0, 800) || title
    setSavingBookmark(true)
    try {
      const existing = await listBookmarks(notebookId)
      if (existing.some(b => b.title === title && b.source_title === source && b.excerpt === excerpt)) {
        setNotice("本章摘要已在收藏夹中。")
        return
      }
      await createBookmark(notebookId, { title, source_title: source, excerpt })
      setNotice("已将本章摘要加入本课收藏夹。")
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "未能收藏本章，请重试。")
    } finally {
      setSavingBookmark(false)
    }
  }

  const handleAddBlockNote = async (blockId: string) => {
    if (!activeBook) return
    const text = (noteDraftMap[blockId] || "").trim()
    if (!text) return
    const existing = activeBook.reader_state.block_notes?.[blockId] ?? []
    const nextNote: BookBlockNote = {
      id: `n-${Date.now()}`,
      text,
      created_at: new Date().toISOString(),
      origin: "user",
    }
    const nextNotes = [...existing, nextNote]
    try {
      const saved = await patchStudyBookReaderState(notebookId, activeBook.id, {
        block_notes: { [blockId]: nextNotes },
      })
      const synced = { ...activeBook, reader_state: saved }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
      setNoteDraftMap((prev) => ({ ...prev, [blockId]: "" }))
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存批注失败")
    }
  }

  const handleDeleteBlockNote = async (blockId: string, noteId: string) => {
    if (!activeBook) return
    const existing = activeBook.reader_state.block_notes?.[blockId] ?? []
    const nextNotes = existing.filter((n) => n.id !== noteId)
    try {
      const saved = await patchStudyBookReaderState(notebookId, activeBook.id, {
        block_notes: { [blockId]: nextNotes },
      })
      const synced = { ...activeBook, reader_state: saved }
      bookDetailCache.set(synced.id, synced)
      setActiveBook(synced)
    } catch {
      // ignore
    }
  }

  const handleDeleteBook = async () => {
    if (!activeBook) return
    if (
      !window.confirm(
        `确定删除交互式精讲教材《${activeBook.title}》吗？不会删除你已收入错题本、笔记和闪卡盒的内容。`,
      )
    ) {
      return
    }
    try {
      await deleteStudyBook(notebookId, activeBook.id)
      bookDetailCache.delete(activeBook.id)
      onForgeDataChanged?.()
      await loadBooks({ silent: true })
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除教材失败")
    }
  }

  const handleExport = async (fmt: "md" | "pdf") => {
    if (!activeBook || exportingFormat) return
    setExportingFormat(fmt)
    setError(null)
    try {
      await downloadForgeFileBlob(
        studyBookExportUrl(notebookId, activeBook.id, fmt),
        `${activeBook.title}.${fmt}`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : `导出 .${fmt} 失败`)
    } finally {
      setExportingFormat(null)
    }
  }

  const getBlockInfoForSelection = useCallback(
    (blockId: string | null): { title: string; markdown: string } => {
      if (!activeChapter || !blockId) {
        return { title: activeChapter?.title ?? "", markdown: "" }
      }
      const blk = activeChapter.blocks.find((b) => b.id === blockId)
      if (!blk) return { title: activeChapter.title, markdown: "" }
      const c = blk.content || {}
      return {
        title: blk.title,
        markdown: String(c.markdown || c.summary_markdown || c.problem_markdown || ""),
      }
    },
    [activeChapter],
  )

  const handleSelectionRewriteSection = useCallback(
    (blockId: string) => {
      setOpenSectionMenuId(blockId)
      if (effectiveLayout !== "scroll") {
        setScrollToBlockRequest((prev) => ({ blockId, nonce: (prev?.nonce ?? 0) + 1 }))
        return
      }
      const targetEl = readerScrollRef.current?.querySelector<HTMLElement>(
        `[data-book-block-id="${blockId}"]`,
      )
      targetEl?.scrollIntoView({ behavior: "smooth", block: "nearest" })
    },
    [effectiveLayout],
  )

  const isOutlineGate = Boolean(activeBook && (activeBook.status === "outline_draft" || editingOutlineMode))
  const isReadingMode = !loading && !detailLoading && !creatingMode && !loadFailedBookId && Boolean(activeBook) && !isOutlineGate

  // Measure actual reading stage box for exact CSS multi-column pagination & <980px spread downgrade
  useEffect(() => {
    if (!isReadingMode) return
    const el = stageBodyRef.current
    if (!el) return
    const syncSize = () => {
      const w = el.clientWidth
      const h = el.clientHeight
      if (w > 0 && h > 0) {
        setStageSize((prev) => (prev.width === w && prev.height === h ? prev : { width: w, height: h }))
      }
    }
    syncSize()
    if (typeof ResizeObserver === "undefined") return
    const ro = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect
      const w = Math.floor(rect?.width ?? el.clientWidth)
      const h = Math.floor(rect?.height ?? el.clientHeight)
      if (w > 0 && h > 0) {
        setStageSize((prev) => (prev.width === w && prev.height === h ? prev : { width: w, height: h }))
      }
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [isReadingMode, activeBook?.id])

  // Split chapter blocks into editorial zones for Direction C paper layout
  const introBlock = activeChapter?.blocks.find((b) => b.block_type === "intro") ?? null
  const bodyBlocks = useMemo(
    () =>
      activeChapter
        ? activeChapter.blocks.filter(
            (b) => b.block_type === "concept" || b.block_type === "worked_example",
          )
        : [],
    [activeChapter],
  )
  const quizBlocks = useMemo(
    () => (activeChapter ? activeChapter.blocks.filter((b) => b.block_type === "checkpoint_quiz") : []),
    [activeChapter],
  )
  const flashcardBlocks = useMemo(
    () => (activeChapter ? activeChapter.blocks.filter((b) => b.block_type === "flashcards") : []),
    [activeChapter],
  )
  const totalQuizCount = useMemo(
    () =>
      quizBlocks.reduce(
        (sum, b) => sum + ((b.content?.questions as unknown[] | undefined)?.length ?? 0),
        0,
      ),
    [quizBlocks],
  )
  const answeredQuizCount = useMemo(() => {
    if (!activeBook) return 0
    const ans = activeBook.reader_state.quiz_answers || {}
    let count = 0
    for (const blk of quizBlocks) {
      const qs = (blk.content?.questions as Array<{ id: string }> | undefined) ?? []
      for (const q of qs) {
        if (ans[`${blk.id}:${q.id}`]?.revealed) count += 1
      }
    }
    return count
  }, [activeBook, quizBlocks])
  const totalFlashcardCount = useMemo(
    () =>
      flashcardBlocks.reduce(
        (sum, b) => sum + ((b.content?.cards as unknown[] | undefined)?.length ?? 0),
        0,
      ),
    [flashcardBlocks],
  )

  const handleFlipAllChapterFlashcards = (reveal: boolean) => {
    const next: Record<string, boolean> = {}
    for (const blk of flashcardBlocks) {
      const cards = (blk.content?.cards as Array<{ id: string }> | undefined) ?? []
      for (const card of cards) {
        next[`${blk.id}:${card.id}`] = reveal
      }
    }
    setFlippedCardMap((prev) => ({ ...prev, ...next }))
  }

  const handleSaveAllChapterFlashcards = async () => {
    if (!activeBook || savingAllCards) return
    setSavingAllCards(true)
    setError(null)
    let latestBook = activeBook
    let newlyAdded = 0
    try {
      const savedSet = new Set(latestBook.reader_state.saved_flashcards || [])
      for (const blk of flashcardBlocks) {
        const cards = (blk.content?.cards as Array<{ id: string }> | undefined) ?? []
        for (const card of cards) {
          const cKey = `${blk.id}:${card.id}`
          if (savedSet.has(cKey)) continue
          const res = await saveStudyBookFlashcard(notebookId, latestBook.id, blk.id, {
            card_id: card.id,
          })
          if (res.added) newlyAdded += 1
          latestBook = {
            ...latestBook,
            reader_state: {
              ...latestBook.reader_state,
              saved_flashcards: res.saved_flashcards,
            },
          }
          savedSet.add(cKey)
        }
      }
      bookDetailCache.set(latestBook.id, latestBook)
      setActiveBook(latestBook)
      setNotice(
        newlyAdded > 0
          ? `已将本章 ${newlyAdded} 张记忆卡全部加入本课 FSRS 闪卡盒！`
          : "本章记忆卡已全部在你的闪卡盒中。",
      )
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量加入闪卡盒失败")
    } finally {
      setSavingAllCards(false)
    }
  }

  const companionAskCounts =
    (activeBook?.meta?.companion_ask_counts as Record<string, number> | undefined) ?? {}
  const isCurrentChapterCompleted = Boolean(
    activeBook &&
      activeChapter &&
      (activeBook.reader_state.completed_chapters || []).includes(activeChapter.id),
  )
  const isCurrentChapterDoubtful = Boolean(
    activeBook &&
      activeChapter &&
      Object.prototype.hasOwnProperty.call(
        activeBook.reader_state.chapter_doubts || {},
        activeChapter.id,
      ),
  )

  const companionConvId = (activeBook?.meta?.companion_conversation_id as string | undefined) ?? null

  return (
    <div
      ref={bookRootRef}
      className={`sn-forge-view sn-book-view${isReadingMode ? " is-reading-canvas" : ""}`}
      data-testid="forge-study-book-view"
    >
      {/* Keep full Forge header ONLY on Create / Outline / Error screens; Reading mode uses minimal book running bar! */}
      {!isReadingMode && (
        <ReaderSlot group="manage"><header className="sn-forge-header">
          <div className="sn-forge-header-left">
            <span className="sn-forge-header-icon sn-forge-tone-book">
              <BookOpen size={16} />
            </span>
            <h2 className="sn-forge-header-title" title={notebookTitle}>交互式精讲教材</h2>
          </div>
          <div className="sn-forge-header-actions">
            {creatingMode && books.length===1 && <button type="button" className="sn-btn"
              onClick={()=>void openBookById(books[0].id)}>返回《{books[0].title}》</button>}
            {books.length>1 && <SelectDropdown<string>
              ariaLabel="切换本课教材"
              size="compact"
              width="auto"
              options={[
                ...(!activeBook ? [{ value: "", label: "选择教材", disabled: true }] : []),
                ...books.map((b) => ({
                  value: b.id,
                  label: `${b.title} · 已编 ${b.ready_chapters} 章`,
                  description: new Date(b.created_at).toLocaleString(),
                })),
              ]}
              value={activeBook?.id ?? ""}
              onChange={(id) => {
                const b = books.find((item) => item.id === id)
                if (b) {
                  if (onOpenItemInTab) onOpenItemInTab(b.id, b.title)
                  else void openBookById(b.id)
                }
              }}
            />}
            <ReaderSlot group="new"><Button data-new-only={!activeBook || undefined}
              type="button"
              size="sm"
              variant={creatingMode ? "secondary" : "default"}
              onClick={() => (focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v))}
              data-testid="book-new-toggle-btn"
            >
              <Plus size={13} />
              <span>{creatingMode && activeBook ? "返回当前教材" : "新建精讲教材"}</span>
            </Button></ReaderSlot>
          </div>
        </header></ReaderSlot>
      )}

      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            onDismiss={() => setError(null)}
          />
        )}
        {notice && (
          <ForgeNoticeBanner
            tone="info"
            message={notice}
            onDismiss={() => setNotice(null)}
          />
        )}
      </ForgeNoticeStack>

      {loading || detailLoading ? (
        <div className="sn-forge-body" data-testid="book-loading-skeleton">
          <DraftCardSkeleton rows={3} label="正在打开交互式精讲教材…" />
        </div>
      ) : loadFailedBookId && !creatingMode && !activeBook ? (
        <div className="sn-forge-body" data-testid="book-load-error-state">
          <div className="sn-book-chapter-uncompiled">
            <AlertTriangle size={22} className="is-err" />
            <p>暂时未能加载这本精讲教材，你可以直接重试。</p>
            <Button
              type="button"
              variant="default"
              onClick={() => void openBookById(loadFailedBookId)}
            >
              <RefreshCw size={14} />
              <span>重新加载教材</span>
            </Button>
          </div>
        </div>
      ) : creatingMode || !activeBook ? (
        /* ==================== 1. CREATE FORM ==================== */
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card">
            <CreationPlan
              kind="book"
              title={titleDraft || notebookTitle}
              summary={chapterCountMode === "auto" ? "自动规划章节" : chapterCountFixed + " 章"}
              parameters={{
                "单章篇幅": BOOK_DEPTH_OPTIONS.find((p) => p.value === depthPreset)?.badge ?? "约 3–5.5 千字",
                "互动微件":
                  widgetModeDraft === "off"
                    ? "关闭（最快）"
                    : widgetModeDraft === "auto"
                      ? "独立自动挂回"
                      : "按需一键生成",
                "思考档位": modelSelection.reasoning_effort
                  ? modelSelection.reasoning_effort === "off"
                    ? "已关闭"
                    : modelSelection.reasoning_effort
                  : "跟随模型默认",
                "预计步骤":
                  widgetModeDraft === "auto"
                    ? "规划目录 → 逐章正文 → 独立微件"
                    : "规划目录 → 确认 → 逐章正文",
              }}
            >
              <p>{BOOK_DEPTH_OPTIONS.find(p => p.value === depthPreset)?.label} · {BOOK_WRITING_STYLE_OPTIONS.find(p => p.value === writingStyleDraft)?.label}</p>
              <ol>{Array.from({length: chapterCountMode === "auto" ? 1 : chapterCountFixed}, (_,i) =>
                <li key={i}>{outlineRows[i]?.title || (chapterCountMode === "auto" ? "按来源规划目录" : "第 " + (i+1) + " 章")}</li>)}</ol>
              <small>生成大纲后可调整章节顺序和目标。</small>
            </CreationPlan>
            <ForgeModelPicker disabled={Boolean(busyMsg)} onChange={handleModelChange} />
            {!allowFreeGen && (
                <ForgeSourcePicker compact
                  notebookId={notebookId}
                  label="选择作为教材依据的课程资料"
                  sources={sources}
                  selectedSourceIds={selectedSourceIds}
                  onChange={setSelectedSourceIds}
                />
              )}
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>每章篇幅</h3>
                <div className="sn-book-depth-strip" role="radiogroup" aria-label="教材篇幅档位">
                  {BOOK_DEPTH_OPTIONS.map((opt) => {
                    const compactRange =
                      opt.value === "exam_sprint"
                        ? "1.5–2.5 千字"
                        : opt.value === "standard"
                          ? "3–5.5 千字"
                          : "5–8.5 千字"
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        role="radio"
                        aria-checked={depthPreset === opt.value}
                        className={`sn-book-depth-pill${depthPreset === opt.value ? " is-active" : ""}`}
                        onClick={() => {
                          setDepthPreset(opt.value)
                          if (!widgetModeTouched) {
                            setWidgetModeDraft(opt.defaultWidgetMode)
                          }
                        }}
                        data-testid={`book-depth-${opt.value}`}
                      >
                        <span className="sn-book-depth-pill-name">
                          <span>{opt.label}</span>
                          {opt.value === "standard" && (
                            <span className="sn-book-depth-rec">推荐</span>
                          )}
                        </span>
                        <span className="sn-mono sn-book-depth-pill-spec">{compactRange}</span>
                      </button>
                    )
                  })}
                </div>
                <p className="sn-book-depth-hint" data-testid="book-depth-active-hint">
                  {BOOK_DEPTH_OPTIONS.find((o) => o.value === depthPreset)?.hint}
                </p>
            </section>
            <section className="sn-core-option secondary">
            <h3><Settings2 size={17} aria-hidden="true"/>章节规划</h3>
              <div className="sn-forge-inline-controls">
                <div className="sn-forge-field" style={{ flex: 1 }}>
                  <span>章节数量</span>
                  <div className="sn-forge-seg">
                    <button
                      type="button"
                      className={chapterCountMode === "auto" ? "is-active" : ""}
                      onClick={() => setChapterCountMode("auto")}
                    >
                      AI 自适应（≤20 章）
                    </button>
                    <button
                      type="button"
                      className={chapterCountMode === "fixed" ? "is-active" : ""}
                      onClick={() => setChapterCountMode("fixed")}
                    >
                      自定义章数
                    </button>
                  </div>
                </div>
                {chapterCountMode === "fixed" && (
                  <div className="sn-forge-field">
                    <span>指定章数</span>
                    <NumberStepper
                      value={chapterCountFixed}
                      min={2}
                      max={20}
                      unit="章"
                      onChange={setChapterCountFixed}
                    />
                  </div>
                )}
              </div>
              <div className="sn-forge-field" style={{ marginTop: 10 }}>
                <span>互动微件（与篇幅独立，独立步骤安全生成）</span>
                <div className="sn-forge-seg" role="radiogroup" aria-label="互动微件策略" data-testid="book-widget-mode-selector">
                  {(
                    [
                      ["off", "关闭（最快）"],
                      ["placeholder", "按需一键生成"],
                      ["auto", "自动独立挂回"],
                    ] as const
                  ).map(([val, lbl]) => (
                    <button
                      key={val}
                      type="button"
                      role="radio"
                      aria-checked={widgetModeDraft === val}
                      className={widgetModeDraft === val ? "is-active" : ""}
                      onClick={() => {
                        setWidgetModeDraft(val)
                        setWidgetModeTouched(true)
                      }}
                      data-testid={`book-widget-mode-${val}`}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
              </div>
            </section>
            <CustomOptions error={error} tags={[!!titleDraft && "名称",writingStyleDraft!=="follow_personalization" && "风格",!!customStyleNoteDraft && "微调",allowFreeGen && "自由规划",!!extraPrompt && "补充要求",focusWeakPoints && "薄弱点"]}>
              <label className="sn-forge-field">
                <span>教材名称（可选）</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={2}
                  allowNewlines={false}
                  placeholder={`${notebookTitle} · 精讲教材`}
                  value={titleDraft}
                  onChange={(e) => setTitleDraft(e.target.value)}
                  data-testid="book-create-title"
                />
              </label>

              <div className="sn-forge-field">
                <span>写作风格（每章可保留多个版本）</span>
                <div className="sn-book-style-groups" role="radiogroup" aria-label="教材写作风格">
                  {BOOK_WRITING_STYLE_GROUPS.map((grp) => (
                    <div key={grp.key} className="sn-book-style-group-row">
                      <span className="sn-book-style-group-label">{grp.label}</span>
                      <div className="sn-book-style-pills">
                        {BOOK_WRITING_STYLE_OPTIONS.filter((o) => o.group === grp.key).map((opt) => (
                          <button
                            key={opt.value}
                            type="button"
                            role="radio"
                            aria-checked={writingStyleDraft === opt.value}
                            className={`sn-book-style-pill${writingStyleDraft === opt.value ? " is-active" : ""}`}
                            onClick={() => setWritingStyleDraft(opt.value)}
                            data-testid={`book-style-${opt.value}`}
                            title={opt.hint}
                          >
                            {opt.label}
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
                <div className="sn-book-style-active-hint">
                  <strong>{writingStyleLabel(writingStyleDraft)}：</strong>
                  <span>{writingStyleHint(writingStyleDraft)}</span>
                </div>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={4}
                  allowNewlines={false}
                  maxLength={160}
                  placeholder="自定义风格微调（可选，如：按考研 408 节奏写、公式符号逐一加中文注释）"
                  value={customStyleNoteDraft}
                  onChange={(e) => setCustomStyleNoteDraft(e.target.value)}
                  data-testid="book-create-custom-style-note"
                />
              </div>
              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>不限定本课来源</strong>
                  <small>允许基于通用教材知识自由规划目录</small>
                </span>
                <SettingSwitch
                  checked={allowFreeGen}
                  onChange={(e) => setAllowFreeGen(e.target.checked)}
                />
              </label>

              <label className="sn-forge-field">
                <span>补充编排要求（可选）</span>
                <textarea
                  rows={2}
                  className="sn-forge-textarea"
                  placeholder="例如：期末共考 9 章，当前仅上传前 7 章课件，请先规划完整 9 章并为第 8、9 章预留占位；偏重期末大题推导"
                  value={extraPrompt}
                  onChange={(e) => setExtraPrompt(e.target.value)}
                />
              </label>

              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>优先标注本课薄弱章节</strong>
                  <small>结合学情档案将薄弱点标为重点深讲</small>
                </span>
                <SettingSwitch
                  checked={focusWeakPoints}
                  onChange={(e) => setFocusWeakPoints(e.target.checked)}
                />
              </label>
            </CustomOptions>
              <div className="sn-plan-submit sn-forge-submit-row">
              <PlanSummary count={allowFreeGen ? 0 : selectedSourceIds.length} free={allowFreeGen} available={modelAvailable}>{chapterCountMode === "auto" ? "自动规划章节" : chapterCountFixed + " 章"}</PlanSummary>
                <Button
                  type="button"
                  variant="default"
                  disabled={Boolean(busyMsg) || Boolean(activeOutlineJob) || !modelAvailable || (!allowFreeGen && !selectedSourceIds.length)}
                  onClick={() => void handleGenerateOutline()}
                  data-testid="book-generate-outline-btn"
                >
                  {busyMsg || activeOutlineJob ? <Loader2 size={14} className="sn-spin" /> : <ListTree size={14} />}
                  <span>
                    {activeOutlineJob
                      ? `${activeOutlineJob.stage_label || "正在规划目录…"} (${activeOutlineJob.progress_pct}%)`
                      : busyMsg || "生成章节大纲（确认后再写正文）"}
                  </span>
                </Button>
              </div>
          </div>
        </div>
      ) : isOutlineGate ? (
        /* ==================== 2. OUTLINE REVIEW GATE ==================== */
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card sn-book-outline-card">
            <div className="sn-forge-group-head">
              <h3 className="sn-forge-group-title">
                第二步：审阅与调整章节大纲（支持预留空章与自定义首批编排）
              </h3>
              <p className="sn-forge-group-desc">
                可调整标题、顺序和资料，新增章节后用「AI 补目标」。未选章节可稍后补编。
              </p>
            </div>

            <div className="sn-forge-inline-controls">
              <label className="sn-forge-field" style={{ flex: 2 }}>
                <span>教材名称</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={2}
                  allowNewlines={false}
                  value={outlineTitle}
                  onChange={(e) => setOutlineTitle(e.target.value)}
                  data-testid="book-outline-title-input"
                />
              </label>
              <div className="sn-forge-field" style={{ flex: 1 }}>
                <span>篇幅档位</span>
                <SelectDropdown<BookDepthPreset>
                  ariaLabel="篇幅档位"
                  size="compact"
                  width="full"
                  options={BOOK_DEPTH_OPTIONS.map((o) => ({ value: o.value, label: o.label }))}
                  value={outlineDepth}
                  onChange={(val) => setOutlineDepth(val)}
                />
              </div>
              <div className="sn-forge-field" style={{ flex: 1 }}>
                <span>默认风格</span>
                <SelectDropdown<BookWritingStyle>
                  ariaLabel="默认风格"
                  size="compact"
                  width="full"
                  options={BOOK_WRITING_STYLE_GROUPS.flatMap((grp): SelectDropdownOption<BookWritingStyle>[] =>
                    BOOK_WRITING_STYLE_OPTIONS.filter((o) => o.group === grp.key).map((o) => ({
                      value: o.value,
                      label: o.label,
                      group: grp.label,
                    })),
                  )}
                  value={outlineStyle}
                  onChange={(val) => setOutlineStyle(val)}
                />
              </div>
            </div>

            <div className="sn-forge-inline-controls">
              <label className="sn-forge-field" style={{ flex: 1 }}>
                <span>一句话简介</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={4}
                  allowNewlines={false}
                  value={outlineSubtitle}
                  onChange={(e) => setOutlineSubtitle(e.target.value)}
                  data-testid="book-outline-subtitle-input"
                />
              </label>
              <label className="sn-forge-field" style={{ flex: 1 }}>
                <span>自定义风格微调（可选）</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={4}
                  allowNewlines={false}
                  maxLength={160}
                  placeholder="如：多举工程案例、每个公式补中文注释"
                  value={outlineCustomStyleNote}
                  onChange={(e) => setOutlineCustomStyleNote(e.target.value)}
                  data-testid="book-outline-style-note-input"
                />
              </label>
            </div>

            {isNarrowOutline && outlineRows.length > 0 && (
              <div className="sn-book-outline-list-bar" data-testid="book-outline-list-bar">
                <span className="sn-book-outline-list-count">
                  共 {outlineRows.length} 章 · 点击单章展开编辑
                </span>
                <button
                  type="button"
                  className="sn-forge-mini-btn"
                  data-testid="book-outline-expand-all-btn"
                  onClick={() => {
                    const allExpanded = expandedOutlineIndices.size >= outlineRows.length
                    setExpandedOutlineIndices(
                      allExpanded ? new Set() : new Set(outlineRows.map((_, i) => i)),
                    )
                  }}
                >
                  {expandedOutlineIndices.size >= outlineRows.length ? "收起全部" : "展开全部"}
                </button>
              </div>
            )}

            <div className="sn-book-outline-list" data-testid="book-outline-editor">
              {outlineRows.map((row, idx) => {
                const isCheckedForInitial = selectedOutlineRowIndices.includes(idx)
                const isExpanded = !isNarrowOutline || expandedOutlineIndices.has(idx)
                const checkboxEl = activeBook.status === "outline_draft" ? (
                  <input
                    type="checkbox"
                    className="sn-book-outline-compile-check"
                    checked={!row.skipped && (initialCompileMode === "all" || (initialCompileMode === "first" ? idx === outlineRows.findIndex((r) => !r.skipped) : initialCompileMode === "custom" && isCheckedForInitial))}
                    disabled={row.skipped}
                    title="勾选后将在确认目录时一并编排本章"
                    aria-label={`勾选首批编排第 ${idx + 1} 章`}
                    data-testid={`book-outline-check-${idx}`}
                    onChange={(e) => {
                      const checked = e.target.checked
                      setInitialCompileMode("custom")
                      setSelectedOutlineRowIndices((prev) => {
                        const base =
                          initialCompileMode === "all"
                            ? outlineRows.map((_, i) => i).filter((i) => !outlineRows[i].skipped)
                            : initialCompileMode === "first"
                              ? [outlineRows.findIndex((r) => !r.skipped)].filter((i) => i >= 0)
                              : initialCompileMode === "none"
                                ? []
                                : prev
                        if (checked) {
                          return Array.from(new Set([...base, idx])).sort((a, b) => a - b)
                        }
                        return base.filter((i) => i !== idx)
                      })
                    }}
                  />
                ) : null

                return (
                <div
                  key={row.id || `draft-${idx}`}
                  className={`sn-book-outline-row${row.skipped ? " is-skipped" : ""}${row.priority_flag === "focus" ? " is-focus" : ""}${!isExpanded ? " is-collapsed" : ""}`}
                  data-testid={`book-outline-row-${idx}`}
                  data-expanded={isExpanded ? "true" : "false"}
                >
                  {isNarrowOutline && !isExpanded ? (
                    <div className="sn-book-outline-compact-head">
                      {checkboxEl}
                      <button
                        type="button"
                        className="sn-book-outline-compact-trigger"
                        aria-expanded={false}
                        data-testid={`book-outline-toggle-${idx}`}
                        onClick={() => toggleOutlineRowExpanded(idx)}
                      >
                        <span className="sn-mono sn-book-ch-num">第 {idx + 1} 章</span>
                        <span className="sn-book-outline-compact-title">
                          {row.title.trim() || "未命名章节"}
                        </span>
                        {row.priority_flag === "focus" && (
                          <span className="sn-book-outline-mini-tag is-focus">重点</span>
                        )}
                        {row.skipped && (
                          <span className="sn-book-outline-mini-tag is-skip">跳过</span>
                        )}
                        <ChevronDown size={15} className="sn-book-outline-chevron" aria-hidden="true" />
                      </button>
                    </div>
                  ) : (
                    <>
                      <div className="sn-book-outline-row-head">
                        <div className="sn-book-outline-row-lead">
                          {checkboxEl}
                          <span className="sn-mono sn-book-ch-num">第 {idx + 1} 章</span>
                          {isNarrowOutline && (
                            <button
                              type="button"
                              className="sn-book-outline-collapse-btn"
                              aria-expanded={true}
                              aria-label={`收起第 ${idx + 1} 章`}
                              data-testid={`book-outline-toggle-${idx}`}
                              onClick={() => toggleOutlineRowExpanded(idx)}
                            >
                              <span>收起</span>
                              <ChevronUp size={14} aria-hidden="true" />
                            </button>
                          )}
                        </div>
                        <AutoGrowTextarea
                          className="sn-forge-input sn-book-outline-title-input"
                          minRows={1}
                          maxRows={3}
                          allowNewlines={false}
                          aria-label={`第 ${idx + 1} 章标题`}
                          value={row.title}
                          onChange={(e) =>
                            setOutlineRows((prev) =>
                              prev.map((it, i) => (i === idx ? { ...it, title: e.target.value } : it)),
                            )
                          }
                          data-testid={`book-outline-row-title-${idx}`}
                        />
                        <div className="sn-book-outline-row-ops">
                          <button
                            type="button"
                            className={`sn-book-chip-toggle${row.priority_flag === "focus" ? " is-on" : ""}`}
                            onClick={() =>
                              setOutlineRows((prev) =>
                                prev.map((it, i) =>
                                  i === idx
                                    ? { ...it, priority_flag: it.priority_flag === "focus" ? "normal" : "focus" }
                                    : it,
                                ),
                              )
                            }
                            title="标记为重点深讲章节"
                          >
                            <Flame size={12} />
                            <span>重点</span>
                          </button>
                          <button
                            type="button"
                            className={`sn-book-chip-toggle${row.skipped ? " is-skip" : ""}`}
                            onClick={() =>
                              setOutlineRows((prev) =>
                                prev.map((it, i) => (i === idx ? { ...it, skipped: !it.skipped } : it)),
                              )
                            }
                            title="已掌握可跳过，不消耗生成额度"
                          >
                            <span>{row.skipped ? "已跳过" : "跳过"}</span>
                          </button>
                          <button
                            type="button"
                            className="sn-forge-icon-btn"
                            disabled={idx === 0}
                            aria-label="上移章节"
                            onClick={() => {
                              setOutlineRows((prev) => {
                                const next = [...prev]
                                ;[next[idx - 1], next[idx]] = [next[idx], next[idx - 1]]
                                return next
                              })
                              setSelectedOutlineRowIndices((prev) =>
                                prev
                                  .map((i) => (i === idx ? idx - 1 : i === idx - 1 ? idx : i))
                                  .sort((a, b) => a - b),
                              )
                              setExpandedOutlineIndices((prev) => {
                                const next = new Set<number>()
                                prev.forEach((i) => {
                                  next.add(i === idx ? idx - 1 : i === idx - 1 ? idx : i)
                                })
                                return next
                              })
                            }}
                          >
                            <ArrowUp size={13} />
                          </button>
                          <button
                            type="button"
                            className="sn-forge-icon-btn"
                            disabled={idx === outlineRows.length - 1}
                            aria-label="下移章节"
                            onClick={() => {
                              setOutlineRows((prev) => {
                                const next = [...prev]
                                ;[next[idx + 1], next[idx]] = [next[idx], next[idx + 1]]
                                return next
                              })
                              setSelectedOutlineRowIndices((prev) =>
                                prev
                                  .map((i) => (i === idx ? idx + 1 : i === idx + 1 ? idx : i))
                                  .sort((a, b) => a - b),
                              )
                              setExpandedOutlineIndices((prev) => {
                                const next = new Set<number>()
                                prev.forEach((i) => {
                                  next.add(i === idx ? idx + 1 : i === idx + 1 ? idx : i)
                                })
                                return next
                              })
                            }}
                          >
                            <ArrowDown size={13} />
                          </button>
                          <button
                            type="button"
                            className="sn-forge-icon-btn is-danger"
                            disabled={outlineRows.length <= 1}
                            aria-label="删除章节"
                            onClick={() => {
                              setOutlineRows((prev) => prev.filter((_, i) => i !== idx))
                              setSelectedOutlineRowIndices((prev) =>
                                prev.filter((i) => i !== idx).map((i) => (i > idx ? i - 1 : i)),
                              )
                              setExpandedOutlineIndices((prev) => {
                                const next = new Set<number>()
                                prev.forEach((i) => {
                                  if (i < idx) next.add(i)
                                  else if (i > idx) next.add(i - 1)
                                })
                                return next
                              })
                            }}
                          >
                            <Trash2 size={13} />
                          </button>
                        </div>
                      </div>
                      <div className="sn-book-outline-goal-row">
                        <AutoGrowTextarea
                          className="sn-forge-input sn-book-outline-goal-input"
                          minRows={1}
                          maxRows={4}
                          allowNewlines={false}
                          aria-label={`第 ${idx + 1} 章学习目标`}
                          placeholder="本章核心学习目标（留空可点「AI 补目标」自动生成）…"
                          value={row.goal}
                          onChange={(e) =>
                            setOutlineRows((prev) =>
                              prev.map((it, i) => (i === idx ? { ...it, goal: e.target.value } : it)),
                            )
                          }
                          data-testid={`book-outline-row-goal-${idx}`}
                        />
                        <button
                          type="button"
                          className="sn-book-outline-ai-btn"
                          disabled={suggestingGoalRowIdx !== null || !row.title.trim()}
                          onClick={() => void handleSuggestChapterGoals([idx])}
                          title="由 AI 结合全书目录与课程资料自动填写本章学习目标和核心概念"
                          data-testid={`book-outline-suggest-row-${idx}`}
                        >
                          {suggestingGoalRowIdx === idx || suggestingGoalRowIdx === "all" ? (
                            <Loader2 size={12} className="sn-spin" />
                          ) : (
                            <Wand2 size={12} />
                          )}
                          <span>AI 补目标</span>
                        </button>
                      </div>
                    </>
                  )}
                </div>
                )
              })}
            </div>

            <div className="sn-book-outline-subtools">
              <div className="sn-book-outline-subtools-left">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={outlineRows.length >= 20}
                  title={outlineRows.length >= 20 ? "单本教材最多支持 20 章" : undefined}
                  onClick={() => {
                    const nextIndex = outlineRows.length
                    setOutlineRows((prev) =>
                      prev.length >= 20
                        ? prev
                        : [
                            ...prev,
                            {
                              title: `新增第 ${prev.length + 1} 章`,
                              goal: "",
                              priority_flag: "normal",
                              skipped: false,
                              estimated_minutes: 10,
                              key_concepts: [],
                            },
                          ],
                    )
                    if (nextIndex < 20) {
                      setExpandedOutlineIndices((prev) => new Set(prev).add(nextIndex))
                    }
                  }}
                  data-testid="book-outline-add-chapter-btn"
                >
                  <Plus size={13} />
                  <span>新增一章（可留空位）</span>
                </Button>
                {outlineRows.some((r) => r.title.trim() && !r.goal.trim()) && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={suggestingGoalRowIdx !== null}
                    onClick={() => {
                      const emptyIndices = outlineRows
                        .map((r, i) => (r.title.trim() && !r.goal.trim() ? i : -1))
                        .filter((i) => i >= 0)
                      void handleSuggestChapterGoals(emptyIndices)
                    }}
                    data-testid="book-outline-suggest-empty-btn"
                  >
                    {suggestingGoalRowIdx === "all" ? (
                      <Loader2 size={13} className="sn-spin" />
                    ) : (
                      <Sparkles size={13} />
                    )}
                    <span>AI 补齐全部空白目标</span>
                  </Button>
                )}
                {sources.length > 0 && (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => setOutlineSourcesOpen((v) => !v)}
                    data-testid="book-outline-sources-toggle"
                  >
                    <span>
                      {outlineSourcesOpen ? "收起关联资料" : `更新本书关联资料（已选 ${outlineSourceIds.length} 份）`}
                    </span>
                    {outlineSourcesOpen ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
                  </Button>
                )}
              </div>

              {outlineSourcesOpen && sources.length > 0 && (
                <div className="sn-book-outline-sources-box" data-testid="book-outline-sources-picker">
                  {changedFiles.length > 0 && (
                    <label>
                      <input type="checkbox" checked={approvedVersions === approvalKey}
                        onChange={e => setApprovedVersions(e.target.checked ? approvalKey : "")} />
                      确认使用当前版本 {changedFiles.map(s => s.filename + " v" + s.version).join("、")}
                    </label>
                  )}
                  <ForgeSourcePicker
                    notebookId={notebookId}
                    label="本书关联的课程资料（后续补传新章节课件后，可在此勾入并保存）"
                    sources={sources}
                    selectedSourceIds={outlineSourceIds}
                    onChange={setOutlineSourceIds}
                  />
                </div>
              )}
            </div>

            {activeBook.status === "outline_draft" && (
              <div className="sn-book-initial-compile-panel" data-testid="book-initial-compile-panel">
                {initialCompileMode !== "none" && (
                  <div className="sn-book-initial-model-row">
                    <span className="sn-book-initial-compile-label">编排模型与档位</span>
                    <ForgeModelPicker
                      compact
                      disabled={Boolean(busyMsg) || Boolean(activeBookCompileJob)}
                      preferredSelection={bookPreferredModel}
                      preferredKey={`outline:${activeBook.id}`}
                      onChange={handleModelChange}
                    />
                  </div>
                )}
                <div className="sn-book-initial-compile-row">
                  <span className="sn-book-initial-compile-label">首批编排范围</span>
                  <div className="sn-forge-seg" role="radiogroup" aria-label="首批编排章节范围">
                    <button
                      type="button"
                      className={initialCompileMode === "first" ? "is-active" : ""}
                      onClick={() => setInitialCompileMode("first")}
                      data-testid="book-compile-mode-first"
                    >
                      仅编第 1 章
                    </button>
                    <button
                      type="button"
                      className={initialCompileMode === "custom" ? "is-active" : ""}
                      onClick={() => {
                        setInitialCompileMode("custom")
                        if (selectedOutlineRowIndices.length === 0) {
                          const first = outlineRows.findIndex((r) => !r.skipped)
                          if (first >= 0) setSelectedOutlineRowIndices([first])
                        }
                      }}
                      data-testid="book-compile-mode-custom"
                    >
                      自定义勾选 ({selectedOutlineRowIndices.filter((i) => outlineRows[i] && !outlineRows[i].skipped).length} 章)
                    </button>
                    <button
                      type="button"
                      className={initialCompileMode === "all" ? "is-active" : ""}
                      onClick={() => setInitialCompileMode("all")}
                      data-testid="book-compile-mode-all"
                    >
                      编排全部 ({outlineRows.filter((r) => r.title.trim() && !r.skipped).length} 章)
                    </button>
                    <button
                      type="button"
                      className={initialCompileMode === "none" ? "is-active" : ""}
                      onClick={() => setInitialCompileMode("none")}
                      data-testid="book-compile-mode-none"
                    >
                      仅存目录暂不编
                    </button>
                  </div>
                </div>

                {initialCompileMode === "custom" && (
                  <div className="sn-book-initial-quick-row">
                    <span>快捷勾选：</span>
                    <button
                      type="button"
                      className="sn-book-quiet-chip"
                      onClick={() =>
                        setSelectedOutlineRowIndices(
                          outlineRows.map((_, i) => i).filter((i) => !outlineRows[i].skipped),
                        )
                      }
                    >
                      全选未跳过
                    </button>
                    {outlineRows.length >= 4 && (
                      <button
                        type="button"
                        className="sn-book-quiet-chip"
                        onClick={() =>
                          setSelectedOutlineRowIndices(
                            outlineRows
                              .map((_, i) => i)
                              .filter((i) => !outlineRows[i].skipped)
                              .slice(0, Math.min(7, outlineRows.length - 1)),
                          )
                        }
                      >
                        选前 {Math.min(7, outlineRows.length - 1)} 章
                      </button>
                    )}
                    <button
                      type="button"
                      className="sn-book-quiet-chip"
                      onClick={() => setSelectedOutlineRowIndices([])}
                    >
                      清空
                    </button>
                    <small>直接勾选上方每章前的复选框，可留出待补资料的末尾空章暂不编排</small>
                  </div>
                )}
              </div>
            )}

            <div className="sn-book-outline-actions sn-plan-submit" data-testid="book-outline-submit-bar">
              <div style={{ flex: 1 }} />

              {activeBook.status !== "outline_draft" && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={Boolean(busyMsg)}
                  onClick={() => {
                    void handleSaveOutline().then((ok) => {
                      if (ok) setEditingOutlineMode(false)
                    })
                  }}
                  data-testid="book-outline-save-btn"
                >
                  <Save size={13} />
                  <span>保存并返回阅读</span>
                </Button>
              )}

              {activeBook.status === "outline_draft" && (
                <Button
                  type="button"
                  variant="default"
                  disabled={Boolean(busyMsg) || Boolean(activeBookCompileJob)}
                  onClick={() => void handleConfirmOutlineAndCompile()}
                  data-testid="book-confirm-outline-btn"
                >
                  {busyMsg ? <Loader2 size={14} className="sn-spin" /> : <Sparkles size={14} />}
                  <span>
                    {busyMsg ||
                      (initialCompileMode === "none"
                        ? "确认并保存目录骨架"
                        : initialCompileMode === "all"
                          ? `确认目录并编排全部 ${outlineRows.filter((r) => r.title.trim() && !r.skipped).length} 章`
                          : initialCompileMode === "custom"
                            ? `确认目录并编排选定的 ${selectedOutlineRowIndices.filter((i) => outlineRows[i] && !outlineRows[i].skipped).length} 章`
                            : "确认目录并编排第 1 章")}
                  </span>
                </Button>
              )}
            </div>
          </div>
        </div>
      ) : (
        /* ==================== 3. DIRECTION C · EDITORIAL PAPER BOOK WORKSPACE ==================== */
        <div className="sn-book-workspace" data-testid="book-reader-workspace">
          {/* Overlay backdrop when TOC acts as slide-over drawer on medium/narrow panes */}
          {tocOpen && (
            <button
              type="button"
              className="sn-book-toc-backdrop"
              aria-label="关闭目录抽屉"
              onClick={() => {
                tocUserToggledRef.current = true
                setTocOpen(false)
              }}
            />
          )}
          {/* Left Collapsible TOC Sidebar */}
          <aside
            className={`sn-book-toc${tocOpen ? "" : " is-collapsed"}`}
            aria-label="教材章节目录"
            aria-hidden={!tocOpen}
            inert={!tocOpen ? true : undefined}
            data-testid="book-toc-sidebar"
          >
            <div className="sn-book-toc-head">
              <div className="sn-book-toc-title-row">
                <span className="sn-book-toc-title" title={activeBook.title}>
                  {activeBook.title}
                </span>
                <button
                  type="button"
                  className="sn-book-icon-btn"
                  onClick={() => {
                    tocUserToggledRef.current = true
                    setTocOpen(false)
                  }}
                  aria-label="收起目录"
                  title="收起目录"
                >
                  <ChevronLeft size={14} />
                </button>
              </div>
              <div className="sn-book-toc-stats">
                <span>
                  已读 {bookProgress.completed}/{bookProgress.activeTotal} 章
                </span>
                {bookProgress.doubtful > 0 && (
                  <>
                    <span>·</span>
                    <span style={{ color: "#d97706", fontWeight: 600 }}>
                      存疑 {bookProgress.doubtful}
                    </span>
                  </>
                )}
                <span>·</span>
                <span>已编 {bookProgress.ready}</span>
              </div>
              <div
                className="sn-book-progress-track"
                title={`已读 ${bookProgress.completed} 章，存疑 ${bookProgress.doubtful} 章`}
              >
                <div
                  className="sn-book-progress-fill"
                  style={{
                    width: `${bookProgress.activeTotal > 0 ? Math.round((bookProgress.completed / bookProgress.activeTotal) * 100) : 0}%`,
                  }}
                />
                {bookProgress.doubtOnly > 0 && (
                  <div
                    className="sn-book-progress-doubt"
                    style={{
                      width: `${bookProgress.activeTotal > 0 ? Math.round((bookProgress.doubtOnly / bookProgress.activeTotal) * 100) : 0}%`,
                    }}
                  />
                )}
              </div>
              {bookProgress.doubtful > 0 && (
                <div className="sn-book-toc-filter-row" data-testid="book-toc-filter-row">
                  <button
                    type="button"
                    className={`sn-book-toc-filter-btn${tocFilter === "all" ? " is-active" : ""}`}
                    onClick={() => setTocFilter("all")}
                  >
                    全部 ({activeBook.chapters.length})
                  </button>
                  <button
                    type="button"
                    className={`sn-book-toc-filter-btn is-doubt${tocFilter === "doubt" ? " is-active" : ""}`}
                    onClick={() => setTocFilter("doubt")}
                    data-testid="book-toc-filter-doubt-btn"
                  >
                    仅看存疑 ({bookProgress.doubtful})
                  </button>
                </div>
              )}
              {activeBookCompileJob && (
                <div className="sn-book-job-banner" data-testid="book-active-compile-banner">
                  <Loader2 size={13} className="sn-spin" />
                  <div className="sn-book-job-banner-copy">
                    <span>{activeBookCompileJob.stage_label || "正在后台编排章节…"}</span>
                    <small>
                      {activeBookCompileJob.model_label ? `${activeBookCompileJob.model_label} · ` : ""}
                      {activeBookCompileJob.progress_pct}%
                    </small>
                  </div>
                </div>
              )}
              {!activeBookCompileJob && activeBook.status === "paused_error" && Boolean(activeBook.meta?.pause_reason) && (
                <div className="sn-book-pause-banner">
                  <AlertTriangle size={13} />
                  <span>{String(activeBook.meta.pause_reason)}</span>
                </div>
              )}
            </div>

            <nav className="sn-book-toc-list">
              {activeBook.chapters
                .filter((ch) => {
                  if (tocFilter !== "doubt") return true
                  return Object.prototype.hasOwnProperty.call(
                    activeBook.reader_state.chapter_doubts || {},
                    ch.id,
                  )
                })
                .map((ch) => {
                  const isSelected = activeChapter?.id === ch.id
                  const isCompleted = (activeBook.reader_state.completed_chapters || []).includes(ch.id)
                  const doubtMap = activeBook.reader_state.chapter_doubts || {}
                  const isDoubtful = Object.prototype.hasOwnProperty.call(doubtMap, ch.id)
                  const doubtNote = isDoubtful ? doubtMap[ch.id] : ""
                  const askCount = Number(companionAskCounts[ch.id] || 0)
                  const isCompiling = compilingChapterId === ch.id || ch.status === "compiling"
                  return (
                    <button
                      key={ch.id}
                      type="button"
                      className={`sn-book-toc-item is-${ch.status}${isSelected ? " is-active" : ""}`}
                      data-testid={`book-toc-ch-${ch.chapter_index}`}
                      onClick={() => handleSelectChapter(ch.id)}
                    >
                      <span
                        className="sn-book-toc-status"
                        title={
                          isDoubtful
                            ? doubtNote
                              ? `本章存疑：${doubtNote}`
                              : "本章已标记存疑"
                            : isCompleted
                              ? "本章已读完"
                              : undefined
                        }
                      >
                        {isCompiling ? (
                          <Loader2 size={13} className="sn-spin" />
                        ) : isDoubtful ? (
                          <HelpCircle size={13.5} className="is-doubt" />
                        ) : isCompleted ? (
                          <CheckCircle2 size={13} className="is-done" />
                        ) : ch.status === "ready" ? (
                          <span className="sn-book-dot is-ready" />
                        ) : ch.status === "failed" ? (
                          <AlertTriangle size={13} className="is-err" />
                        ) : ch.status === "skipped" ? (
                          <span className="sn-book-dot is-skipped" />
                        ) : (
                          <span className="sn-book-dot is-pending" />
                        )}
                      </span>
                      <span className="sn-book-toc-item-copy">
                        <span className="sn-book-toc-item-title">
                          {ch.chapter_index}. {ch.title}
                        </span>
                        {isDoubtful && doubtNote && (
                          <span className="sn-book-toc-doubt-note">? {doubtNote}</span>
                        )}
                        <span className="sn-book-toc-item-meta">
                          {isCompiling
                            ? "正在编排中…"
                            : ch.status === "ready"
                              ? isDoubtful
                                ? "已标存疑"
                                : isCompleted
                                  ? "已读完"
                                  : `约 ${ch.estimated_minutes} 分钟`
                              : ch.status === "skipped"
                                ? "已跳过"
                                : ch.status === "failed"
                                  ? "编译失败 · 点此重试"
                                  : "点开按需编排"}
                          {askCount > 0 && (
                            <span className="sn-book-toc-ask-pill">伴读 {askCount}</span>
                          )}
                        </span>
                      </span>
                      {ch.priority_flag === "focus" && ch.status !== "skipped" && (
                        <span className="sn-book-focus-pill" title="重点深讲章节">
                          重点
                        </span>
                      )}
                    </button>
                  )
                })}
            </nav>

            <div className="sn-book-toc-foot">
              {bookProgress.pending > 0 && (
                <Button
                  type="button"
                  size="sm"
                  variant="default"
                  disabled={Boolean(busyMsg) || Boolean(compilingChapterId) || Boolean(activeBookCompileJob)}
                  onClick={handleOpenBatchCompileModal}
                  data-testid="book-compile-all-btn"
                >
                  {activeBookCompileJob ? <Loader2 size={12.5} className="sn-spin" /> : <Play size={12.5} />}
                  <span>
                    {activeBookCompileJob
                      ? `编排中 (${activeBookCompileJob.progress_pct}%)`
                      : activeBook.status === "paused_error"
                        ? `批量续编章节（剩 ${bookProgress.pending} 章）`
                        : `批量编排章节（剩 ${bookProgress.pending} 章）`}
                  </span>
                </Button>
              )}
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  syncOutlineDraft(activeBook)
                  setEditingOutlineMode(true)
                }}
              >
                <ListTree size={12.5} />
                <span>调整章节目录</span>
              </Button>
            </div>
          </aside>

          {/* Center Direction-C Book Stage */}
          <div className="sn-book-stage-col">
            {/* Minimal Running Book Header + Triangle Toggle for Hideable Tools */}
            <ReaderSlot group="read"><div className="sn-book-running-bar" data-testid="book-running-bar">
              <div className="sn-book-running-left">
                {navigation && <button type="button" className="sn-book-chrome-btn" title="返回课程首页"
                  aria-label="返回课程首页" onClick={navigation.home}><ArrowLeft size={17}/></button>}
                  {books.length > 1 && (
                    <SelectDropdown<string>
                      ariaLabel="切换本课教材"
                      size="compact"
                      width="auto"
                      className="sn-book-switcher-select"
                      options={books.map((b) => ({
                        value: b.id,
                        label: b.title,
                        description: `已编 ${b.ready_chapters} 章 · ${new Date(b.created_at).toLocaleString()}`,
                      }))}
                      value={activeBook.id}
                      onChange={(id) => {
                        const target = books.find((b) => b.id === id)
                        if (!target) return
                        if (onOpenItemInTab) {
                          onOpenItemInTab(target.id, target.title)
                        } else {
                          void openBookById(target.id)
                        }
                      }}
                    />
                  )}
                {books.length>1&&<button type="button" title="新建教材" aria-label="新建教材" className="sn-book-chrome-btn"
                  onClick={() => (focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode(true))}><Plus size={15}/></button>}
                {books.length<=1 && activeChapter && <span className="sn-book-running-crumb" title={activeBook.title}>
                  精讲教材<span className="sn-book-running-sep"> / </span>
                  <strong>第 {activeChapter.chapter_index} 章</strong> / {activeBook.chapters.length}
                </span>}
              </div>
              <div className="sn-book-running-right">
                <HeaderFold surface="book" />
                <button
                  type="button"
                  className={`sn-book-chrome-btn${tocOpen ? " is-active" : ""}`}
                  onClick={() => {
                    tocUserToggledRef.current = true
                    setTocOpen((v) => !v)
                  }}
                  aria-expanded={tocOpen}
                  aria-label="目录" title="章节目录" data-testid="book-toc-toggle-btn"
                >
                  <Menu size={17} />
                </button>
                {activeChapter?.status === "ready" && <button type="button" className="sn-book-chrome-btn"
                  title="收藏本章摘要" aria-label="收藏本章摘要" disabled={savingBookmark}
                  onClick={() => void saveChapter()}><BookmarkPlus size={17}/></button>}
                {navigation && <button type="button" className="sn-book-chrome-btn"
                  title="阅读设置" aria-label="阅读设置" onClick={navigation.settings}><Type size={17}/></button>}
                {navigation?.toggleFocus && <button type="button" className="sn-book-chrome-btn"
                  title={navigation.focused ? "退出专注" : "教材专注"} aria-pressed={navigation.focused}
                  aria-label="教材专注" onClick={navigation.toggleFocus}>
                  {navigation.focused ? <Minimize size={16}/> : <Maximize size={16}/>}
                </button>}
                {/* Reading Layout / Spread / Turn Effects Popover */}
                <BookLayoutPopover
                  open={layoutPopoverOpen}
                  onToggleOpen={() => {
                    setLayoutPopoverOpen((v) => !v)
                    setStylePopoverOpen(false)
                  }}
                  onClose={() => setLayoutPopoverOpen(false)}
                  prefs={readerPrefs}
                  effectiveLayout={effectiveLayout}
                  onChangeLayout={handleChangeReadingLayout}
                  onChangeEffect={handleChangeTurnEffect}
                  onChangeSpeed={handleChangeTurnSpeed}
                />

                {/* Chapter Style Versions Popover (ONLY on compiled chapters: instant switch for cached variants, explicit AI generate for new styles) */}
                {activeChapter && activeChapter.status === "ready" && (
                  <div className="sn-book-style-popover-wrap">
                    <button
                      type="button"
                      className={`sn-book-chrome-btn${stylePopoverOpen ? " is-active" : ""}`}
                      onClick={() => {
                        setStylePopoverOpen((v) => !v)
                        setLayoutPopoverOpen(false)
                        setPendingGenerateStyle(null)
                      }}
                      aria-expanded={stylePopoverOpen}
                      disabled={switchingStyle}
                      title={`本章风格 · ${writingStyleLabel(activeChapterStyle)}`}
                      data-testid="book-style-toggle-btn"
                    >
                      <PenLine size={16}/><span className="sn-book-action-label">风格<span className="sn-book-style-name">：{writingStyleLabel(activeChapterStyle)}</span></span>
                      {activeChapterVariants.length > 1 && (
                        <span className="sn-book-style-count-pill" data-testid="book-style-variant-count">
                          {activeChapterVariants.length}版
                        </span>
                      )}
                    </button>
                    {stylePopoverOpen && (
                      <ActionPanel label="本章风格" dismiss={()=>setStylePopoverOpen(false)}><div
                        className="sn-book-style-popover"
                        role="dialog"
                        aria-label="本章写作风格与多版本切换"
                        data-testid="book-style-popover"
                      >
                        <div className="sn-book-style-popover-head">
                          <strong>本章风格版本</strong>
                          <span>已生成版秒切对照；新风格将调用 AI 生成并保留原版</span>
                        </div>
                        <div className="sn-book-style-popover-groups">
                          {BOOK_WRITING_STYLE_GROUPS.map((grp) => (
                            <div key={grp.key} className="sn-book-style-pop-group">
                              <div className="sn-book-style-pop-group-label">{grp.label}</div>
                              <div className="sn-book-style-pop-chips">
                                {BOOK_WRITING_STYLE_OPTIONS.filter((o) => o.group === grp.key).map(
                                  (opt) => {
                                    const isCurrent = activeChapterStyle === opt.value
                                    const isGenerated = activeChapterVariantSet.has(opt.value)
                                    const isPendingSel = pendingGenerateStyle === opt.value
                                    return (
                                      <button
                                        key={opt.value}
                                        type="button"
                                        disabled={switchingStyle || Boolean(compilingChapterId)}
                                        className={`sn-book-style-chip${isCurrent ? " is-current" : isGenerated ? " is-cached" : ""}${isPendingSel ? " is-selected" : ""}`}
                                        data-testid={`book-chapter-style-opt-${opt.value}`}
                                        title={opt.hint}
                                        onClick={() => {
                                          if (isCurrent) {
                                            setPendingGenerateStyle(null)
                                            return
                                          }
                                          if (isGenerated) {
                                            void handleSwitchChapterStyleVariant(
                                              activeChapter.id,
                                              opt.value,
                                            )
                                            return
                                          }
                                          setPendingGenerateStyle(opt.value)
                                        }}
                                      >
                                        <span>{opt.label}</span>
                                        {isCurrent ? (
                                          <span className="sn-book-style-chip-tag is-cur">当前</span>
                                        ) : isGenerated ? (
                                          <span className="sn-book-style-chip-tag is-ready">已生成</span>
                                        ) : null}
                                      </button>
                                    )
                                  },
                                )}
                              </div>
                            </div>
                          ))}
                        </div>
                        {pendingGenerateStyle ? (
                          <div
                            className="sn-book-style-popover-confirm"
                            data-testid="book-style-generate-confirm"
                          >
                            <p>
                              <strong>{writingStyleLabel(pendingGenerateStyle)}</strong>：
                              {writingStyleHint(pendingGenerateStyle)}
                            </p>
                            <small>
                              将调用 AI 为本章生成新版本，当前「{writingStyleLabel(activeChapterStyle)}」版会自动保留可随时切回。
                            </small>
                            <Button
                              type="button"
                              size="sm"
                              variant="default"
                              disabled={Boolean(compilingChapterId)}
                              onClick={() =>
                                void handleCompileChapter(
                                  activeChapter.id,
                                  true,
                                  pendingGenerateStyle,
                                  false,
                                )
                              }
                              data-testid="book-style-generate-btn"
                            >
                              {compilingChapterId === activeChapter.id ? (
                                <Loader2 size={12.5} className="sn-spin" />
                              ) : (
                                <Sparkles size={12.5} />
                              )}
                              <span>生成本章「{writingStyleLabel(pendingGenerateStyle)}」版</span>
                            </Button>
                          </div>
                        ) : (
                          <div className="sn-book-style-popover-foot-hint">
                            <span>
                              当前「{writingStyleLabel(activeChapterStyle)}」：
                              {writingStyleHint(activeChapterStyle)}
                            </span>
                          </div>
                        )}
                      </div></ActionPanel>
                    )}
                  </div>
                )}

                <ReaderSlot group="manage"><button
                  type="button"
                  className={`sn-book-chrome-btn sn-book-tools-toggle${toolsOpen ? " is-active" : ""}`}
                  onClick={() => setToolsOpen((v) => !v)}
                  aria-expanded={toolsOpen}
                  aria-controls="book-tools-drawer"
                  title="教材工具与导出" data-testid="book-tools-toggle-btn"
                >
                  <Ellipsis size={18}/><span className="sn-book-action-label">{toolsOpen ? "收起工具" : "工具"}</span>
                </button></ReaderSlot>
              </div>
            </div></ReaderSlot>

            {publication && <BookPublication key={activeBook.id} book={activeBook}
              chapter={activeChapter} onClose={() => setPublication(false)} />}
            {/* Hideable Tools Drawer (hidden by default for distraction-free reading!) */}
            {toolsOpen && (
              <ReaderSlot group="manage"><ActionPanel label="教材工具" dismiss={()=>setToolsOpen(false)}><div
                id="book-tools-drawer"
                className="sn-book-tools-drawer"
                data-testid="book-tools-drawer"
              >
                <div className="sn-book-tools-group">
                  {activeChapter && activeChapter.status === "ready" && (
                    <Button
                      type="button"
                      size="sm"
                      variant={
                        (activeBook.reader_state.completed_chapters || []).includes(activeChapter.id)
                          ? "default"
                          : "outline"
                      }
                      onClick={() => void handleToggleChapterComplete(activeChapter.id)}
                      data-testid="book-toggle-complete-btn"
                    >
                      <CheckCircle2 size={13} />
                      <span>
                        {(activeBook.reader_state.completed_chapters || []).includes(activeChapter.id)
                          ? "已完成本章"
                          : "标记本章已读"}
                      </span>
                    </Button>
                  )}
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={Boolean(exportingFormat)}
                    onClick={() => void handleExport("md")}
                    data-exam-export="md"
                    data-testid="book-export-md-btn"
                  >
                    {exportingFormat === "md" ? (
                      <Loader2 size={13} className="sn-spin" />
                    ) : (
                      <Download size={13} />
                    )}
                    <span>导出 .md</span>
                  </Button>
                  {activeBook.chapters.some(hasHandout) && (
                    <Button type="button" size="sm" variant="outline"
                      disabled={Boolean(exportingFormat)}
                      onClick={() => setPublication(true)} data-testid="book-export-pdf-btn">
                      <Download size={13} /><span>导出 PDF</span>
                    </Button>
                  )}
                  <PublishForgeSourceButton
                    notebookId={notebookId}
                    selection={{ kind: "study_book", asset_id: activeBook.id, revision: activeBook.revision }}
                    label="加入课程来源"
                    onPublished={setNotice}
                    onOpenSource={onOpenSource}
                  />
                </div>

                <div className="sn-book-tools-group">
                  {activeChapter && activeChapter.status === "ready" && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={compilingChapterId === activeChapter.id}
                      onClick={() => void handleCompileChapter(activeChapter.id, true)}
                    >
                      <RefreshCw
                        size={12.5}
                        className={compilingChapterId === activeChapter.id ? "sn-spin" : ""}
                      />
                      <span>重编本章</span>
                    </Button>
                  )}
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      syncOutlineDraft(activeBook)
                      setEditingOutlineMode(true)
                    }}
                  >
                    <ListTree size={12.5} />
                    <span>调整目录</span>
                  </Button>
                  <ReaderSlot group="new"><Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => (focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode(true))}
                    data-testid="book-new-toggle-btn"
                  >
                    <Plus size={12.5} />
                    <span>新建教材</span>
                  </Button></ReaderSlot>
                  <ReaderSlot group="manage"><button
                    type="button"
                    aria-label="删除教材"
                    title="删除这本精讲教材"
                    className="sn-forge-icon-btn is-danger"
                    onClick={() => void handleDeleteBook()}
                  >
                    <Trash2 size={14} />
                  </button></ReaderSlot>
                </div>

                <div className="sn-book-tools-style-row" data-testid="book-default-style-row">
                  <span className="sn-book-tools-style-label">后续章节默认风格</span>
                  <SelectDropdown<BookWritingStyle>
                    ariaLabel="后续章节默认风格"
                    size="compact"
                    width="auto"
                    className="sn-book-switcher-select"
                    options={BOOK_WRITING_STYLE_GROUPS.flatMap((grp): SelectDropdownOption<BookWritingStyle>[] =>
                      BOOK_WRITING_STYLE_OPTIONS.filter((o) => o.group === grp.key).map((o) => ({
                        value: o.value,
                        label: o.label,
                        group: grp.label,
                      })),
                    )}
                    value={defaultStyleDraft}
                    onChange={(val) => setDefaultStyleDraft(val)}
                  />
                  <AutoGrowTextarea
                    className="sn-book-tools-style-input"
                    minRows={1}
                    maxRows={3}
                    allowNewlines={false}
                    maxLength={160}
                    placeholder="自定义风格补充（仅影响后续未编章节）"
                    value={defaultStyleNoteDraft}
                    onChange={(e) => setDefaultStyleNoteDraft(e.target.value)}
                  />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={savingStyle}
                    onClick={() => void handleUpdateBookDefaultStyle()}
                    data-testid="book-save-default-style-btn"
                  >
                    <Save size={12} />
                    <span>保存默认</span>
                  </Button>
                </div>
              </div></ActionPanel></ReaderSlot>
            )}

            {/* Main Paper Reading Canvas (Paginated Single/Spread OR Continuous Scroll) */}
            <div className="sn-book-stage-body" ref={stageBodyRef}>
              {(() => {
                const chapterInnerNode = activeChapter ? (
                  <>
                  {/* Editorial Chapter Masthead */}
                  <header className="sn-book-paper-masthead">
                    <div className="sn-book-paper-kicker">
                      <span className="sn-mono">
                        第 {activeChapter.chapter_index} 章
                      </span>
                      <span className="sn-book-kicker-dot">·</span>
                      <span className="sn-book-kicker-meta">
                        <Clock size={12} /> 约 {activeChapter.estimated_minutes} 分钟
                      </span>
                      {activeChapter.priority_flag === "focus" && (
                        <Badge variant="accent">重点深讲</Badge>
                      )}
                      {activeChapter.compiled_model && (
                        <span className="sn-book-kicker-model" title={activeChapter.compiled_model}>
                          {activeChapter.compiled_model}
                        </span>
                      )}
                    </div>
                    <h1 className="sn-book-paper-h1">{activeChapter.title}</h1>
                    {!introBlock && activeChapter.goal && (
                      <p className="sn-book-paper-lead">{activeChapter.goal}</p>
                    )}
                  </header>

                  {activeBook.source_ids.length > 0 && (
                    <details key={activeChapter.id} className="sn-book-outline-sources-box">
                      <summary>
                        本章取材 · {chapterIds ? "指定 " + chapterIds.length + " 份" : "从全书 " + activeBook.source_ids.length + " 份中自动选取"}
                      </summary>
                      <p>仅影响本章单独编写或重编。手动选择后，只从勾选的资料中取材。</p>
                      <ForgeSourcePicker notebookId={notebookId} compact
                        label="仅用于单章编写或重编，勾选后只读指定资料"
                        sources={sources.filter(s => activeBook.source_ids.includes(s.id))}
                        selectedSourceIds={chapterIds ?? activeBook.source_ids}
                        onChange={ids => setChapterChoice({ chapter: activeChapter.id, ids })} />
                      {chapterIds && <Button size="sm" variant="outline" onClick={() => setChapterChoice(undefined)}>恢复自动取材</Button>}
                      <Button size="sm" variant="outline" onClick={() => {
                        syncOutlineDraft(activeBook)
                        setOutlineSourcesOpen(true)
                        setEditingOutlineMode(true)
                      }}>核对全书资料与版本</Button>
                      {supports("forge") && <ChapterMaterialPreview
                        key={JSON.stringify([notebookId, activeBook.id, activeBook.revision, activeChapter.id,
                          chapterIds, modelSelection, sources.map(s => [s.id, s.version])])}
                        notebook={notebookId} book={activeBook.id} chapter={activeChapter.id}
                        selection={{ ...modelSelection, source_ids: chapterIds }} />}
                    </details>
                  )}

                  {chapterEvidence && (
                    <details key={activeChapter.id + activeChapterStyle} className="sn-book-outline-sources-box">
                      <summary>
                        编写依据 · {chapterEvidence.sources.length} 段
                        {chapterEvidence.selection && "（指定 " + chapterEvidence.selection.length + " 份）"}
                        {chapterEvidence.gaps.length > 0 && " · " + chapterEvidence.gaps.length + " 项待核对"}
                      </summary>
                      {chapterEvidence.gaps.map((gap, i) => <p key={i}>{gap}</p>)}
                      <ChapterCitations notebookId={notebookId} evidence={chapterEvidence}
                        references={chapterSourceRefs} onOpenSource={onOpenSource} />
                    </details>
                  )}

                  {/* Chapter Pending / Failed / Skipped State */}
                  {activeChapter.status !== "ready" ? (
                    <div className="sn-book-chapter-uncompiled" data-testid="book-chapter-pending-card">
                      {activeChapter.status === "skipped" ? (
                        <>
                          <p>你已将本章标记为「跳过」（不消耗生成额度）。</p>
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            onClick={() => void handleCompileChapter(activeChapter.id, true)}
                          >
                            取消跳过并编排本章
                          </Button>
                        </>
                      ) : (
                        <>
                          {activeChapter.status === "failed" &&
                            activeChapter.error_message &&
                            compilingChapterId !== activeChapter.id &&
                            !activeBookCompileJob && (
                              <div
                                className="sn-forge-alert is-error"
                                style={{ margin: 0, width: "100%" }}
                                data-testid="book-chapter-failed-alert"
                              >
                                上次编排失败：{activeChapter.error_message}
                              </div>
                            )}
                          {activeBookCompileJob && (
                            <div className="sn-book-job-banner" style={{ width: "100%" }} data-testid="book-pending-active-job-hint">
                              <Loader2 size={13} className="sn-spin" />
                              <div className="sn-book-job-banner-copy">
                                <span>
                                  后台编排进行中：{activeBookCompileJob.stage_label || "正在编排章节…"}（{activeBookCompileJob.progress_pct}%）
                                </span>
                                <small>可在右侧制作进度栏查看详情或取消，已编完章节可直接点开阅读。</small>
                              </div>
                            </div>
                          )}
                          <p>
                            <strong>按需编排保护</strong>：本章正文尚未生成，选好模型与写作风格后点击编排，直接一步按目标风格产出。
                          </p>
                          <div className="sn-book-pending-controls">
                            <ForgeModelPicker
                              compact
                              disabled={Boolean(compilingChapterId) || Boolean(activeBookCompileJob)}
                              preferredSelection={bookPreferredModel}
                              preferredKey={`pending:${activeBook.id}`}
                              onChange={handleModelChange}
                            />
                            <div className="sn-book-pending-style-row">
                              <span>本章风格</span>
                              <SelectDropdown<BookWritingStyle>
                                ariaLabel="本章风格"
                                triggerTestId="book-pending-style-select"
                                size="compact"
                                width="auto"
                                options={BOOK_WRITING_STYLE_GROUPS.flatMap((grp): SelectDropdownOption<BookWritingStyle>[] =>
                                  BOOK_WRITING_STYLE_OPTIONS.filter((o) => o.group === grp.key).map((o) => ({
                                    value: o.value,
                                    label: o.label,
                                    group: grp.label,
                                  })),
                                )}
                                value={pendingCompileStyle ?? bookDefaultStyle}
                                onChange={(val) => setPendingCompileStyle(val)}
                              />
                            </div>
                          </div>
                          <small className="sn-book-pending-style-hint">
                            {writingStyleHint(pendingCompileStyle ?? bookDefaultStyle)}
                          </small>
                          <div className="sn-book-pending-actions">
                            <Button
                              type="button"
                              variant="default"
                              disabled={Boolean(compilingChapterId) || Boolean(activeBookCompileJob)}
                              onClick={() =>
                                void handleCompileChapter(
                                  activeChapter.id,
                                  true,
                                  pendingCompileStyle ?? bookDefaultStyle,
                                  false,
                                )
                              }
                              data-testid="book-compile-chapter-btn"
                            >
                              {compilingChapterId === activeChapter.id || activeChapter.status === "compiling" ? (
                                <Loader2 size={14} className="sn-spin" />
                              ) : (
                                <Sparkles size={14} />
                              )}
                              <span>
                                {compilingChapterId === activeChapter.id || activeChapter.status === "compiling"
                                  ? `正在编排第 ${activeChapter.chapter_index} 章…`
                                  : `立即编排第 ${activeChapter.chapter_index} 章正文`}
                              </span>
                            </Button>
                            {sources.length > 0 && (
                              <Button
                                type="button"
                                size="sm"
                                variant="outline"
                                onClick={() => {
                                  syncOutlineDraft(activeBook)
                                  setOutlineSourcesOpen(true)
                                  setEditingOutlineMode(true)
                                }}
                                data-testid="book-pending-update-sources-btn"
                              >
                                <ListTree size={13} />
                                <span>更新关联资料（{activeBook.source_ids.length} 份）</span>
                              </Button>
                            )}
                          </div>
                        </>
                      )}
                    </div>
                  ) : (
                    /* ==================== CONTINUOUS EDITORIAL BOOK BODY ==================== */
                    <>
                      {/* Intro Lead + 30-Second Core Anchor */}
                      {introBlock && (() => {
                        const ic = introBlock.content || {}
                        const goals = (ic.learning_goals as string[] | undefined) ?? []
                        const summaryMd = String(ic.summary_markdown || "")
                        const prereq = String(ic.prerequisite_hint || "")
                        return (
                          <div
                            className="sn-book-intro-zone"
                            data-book-block-id={introBlock.id}
                            data-testid="book-block-intro"
                          >
                            {summaryMd && (
                              <div className="sn-book-paper-prose sn-book-paper-lead">
                                <SafeMarkdownContent content={summaryMd} />
                              </div>
                            )}
                            {goals.length > 0 && (
                              <div className="sn-book-anchor-box" data-testid="book-core-anchor">
                                <div className="sn-book-anchor-head">本章 30 秒核心定锚</div>
                                <ul className="sn-book-anchor-list">
                                  {goals.map((g, gi) => (
                                    <li key={gi}>
                                      <SafeMarkdownContent content={g} />
                                    </li>
                                  ))}
                                </ul>
                                {prereq && (
                                  <div className="sn-book-anchor-prereq">
                                    <strong>前置衔接：</strong>
                                    <SafeMarkdownContent content={prereq} />
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        )
                      })()}

                      {/* Flowing Sections (concept + legacy worked_example rendered cleanly as continuous prose) */}
                      <div className="sn-book-prose-flow">
                        {bodyBlocks.map((block) => {
                          const c = block.content || {}
                          const isRewriting = rewritingBlockId === block.id
                          const blockNotes = activeBook.reader_state.block_notes?.[block.id] ?? []
                          const menuOpen = openSectionMenuId === block.id
                          const noteOpen = noteOpenMap[block.id] ?? blockNotes.length > 0
                          const isEditingThis = editingBlock?.id === block.id

                          return (
                            <section
                              key={block.id}
                              className="sn-book-section"
                              data-book-block-id={block.id}
                              data-testid={`book-block-${block.block_type}`}
                            >
                              {/* Section Heading + Click-Toggled Triangle Menu (NO hover-only!) */}
                              <div className="sn-book-sec-head">
                                <h2 className="sn-book-paper-h2">{block.title}</h2>
                                <div className="sn-book-sec-trigger-group">
                                  {isRewriting && (
                                    <span className="sn-book-sec-rewriting">
                                      <Loader2 size={12} className="sn-spin" />
                                      <span>改写中…</span>
                                    </span>
                                  )}
                                  {blockNotes.length > 0 && !menuOpen && (
                                    <button
                                      type="button"
                                      className="sn-book-note-pill"
                                      onClick={() =>
                                        setNoteOpenMap((prev) => ({
                                          ...prev,
                                          [block.id]: !(prev[block.id] ?? blockNotes.length > 0),
                                        }))
                                      }
                                      aria-expanded={noteOpen} title="展开/收起本节批注"
                                    >
                                      <StickyNote size={11.5} />
                                      <span>{blockNotes.length}</span>
                                    </button>
                                  )}
                                  <button
                                    type="button"
                                    className={`sn-book-tri-btn${menuOpen ? " is-open" : ""}`}
                                    aria-expanded={menuOpen}
                                    aria-label={menuOpen ? `收起「${block.title}」菜单` : `展开「${block.title}」菜单`}
                                    title={menuOpen ? "收起本节操作菜单" : "展开本节操作（改写 / 手编 / 批注）"}
                                    onClick={() =>
                                      setOpenSectionMenuId((prev) => (prev === block.id ? null : block.id))
                                    }
                                    data-testid={`book-section-menu-toggle-${block.id}`}
                                  >
                                    {menuOpen ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                                  </button>
                                </div>
                              </div>

                              {/* Click-toggled slim section action strip */}
                              {menuOpen && (
                                <div
                                  className="sn-book-sec-menu"
                                  role="toolbar"
                                  aria-label={`「${block.title}」本节操作`}
                                  data-testid={`book-section-menu-${block.id}`}
                                >
                                  <button
                                    type="button"
                                    className="sn-book-sec-action"
                                    disabled={isRewriting}
                                    onClick={() => void handleRewriteBlock(block, "simplify")}
                                    data-testid={`book-block-simplify-${block.id}`}
                                  >
                                    <Wand2 size={12} />
                                    <span>通俗改写本节</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="sn-book-sec-action"
                                    disabled={isRewriting}
                                    onClick={() => void handleRewriteBlock(block, "condense")}
                                  >
                                    <span>精简本节</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="sn-book-sec-action"
                                    disabled={isRewriting}
                                    onClick={() => void handleRewriteBlock(block, "deepen")}
                                  >
                                    <span>深化推导</span>
                                  </button>
                                  <button
                                    type="button"
                                    className={`sn-book-sec-action${openSectionRestyleId === block.id ? " is-active" : ""}`}
                                    disabled={isRewriting}
                                    onClick={() =>
                                      setOpenSectionRestyleId((prev) =>
                                        prev === block.id ? null : block.id,
                                      )
                                    }
                                    aria-expanded={openSectionRestyleId === block.id}
                                    data-testid={`book-block-restyle-toggle-${block.id}`}
                                  >
                                    <Sparkles size={12} />
                                    <span>换风格重写</span>
                                    {openSectionRestyleId === block.id ? (
                                      <ChevronUp size={11.5} />
                                    ) : (
                                      <ChevronDown size={11.5} />
                                    )}
                                  </button>
                                  <button
                                    type="button"
                                    className="sn-book-sec-action"
                                    onClick={() => {
                                      const rawMd =
                                        block.block_type === "worked_example"
                                          ? String(c.problem_markdown || "")
                                          : String(c.markdown || "")
                                      setEditingBlock({
                                        id: block.id, title: block.title, markdown: rawMd,
                                        base: { base_revision: block.revision, base_title: block.title, base_markdown: rawMd },
                                      })
                                      setOpenSectionMenuId(null)
                                    }}
                                  >
                                    <Edit3 size={12} />
                                    <span>手动编辑</span>
                                  </button>
                                  <button
                                    type="button"
                                    className="sn-book-sec-action"
                                    onClick={() => {
                                      setNoteOpenMap((prev) => ({
                                        ...prev,
                                        [block.id]: !(prev[block.id] ?? blockNotes.length > 0),
                                      }))
                                      setOpenSectionMenuId(null)
                                    }}
                                    data-testid={`book-block-note-btn-${block.id}`}
                                  >
                                    <StickyNote size={12} />
                                    <span>批注{blockNotes.length > 0 ? ` (${blockNotes.length})` : ""}</span>
                                  </button>
                                  {openSectionRestyleId === block.id && (
                                    <div
                                      className="sn-book-sec-restyle-bar"
                                      data-testid={`book-block-restyle-bar-${block.id}`}
                                    >
                                      {BOOK_WRITING_STYLE_OPTIONS.map((opt) => (
                                        <button
                                          key={opt.value}
                                          type="button"
                                          className="sn-book-sec-restyle-chip"
                                          disabled={isRewriting}
                                          title={opt.hint}
                                          onClick={() =>
                                            void handleRewriteBlock(block, "restyle", opt.value)
                                          }
                                        >
                                          {opt.label}
                                        </button>
                                      ))}
                                    </div>
                                  )}
                                </div>
                              )}

                              {/* Inline Manual Markdown Editor */}
                              {isEditingThis ? (
                                <div className="sn-book-inline-editor">
                                  <AutoGrowTextarea
                                    className="sn-forge-input"
                                    minRows={1}
                                    maxRows={2}
                                    allowNewlines={false}
                                    value={editingBlock.title}
                                    onChange={(e) =>
                                      setEditingBlock((prev) =>
                                        prev ? { ...prev, title: e.target.value } : prev,
                                      )
                                    }
                                  />
                                  <textarea
                                    rows={8}
                                    className="sn-forge-textarea sn-mono"
                                    value={editingBlock.markdown}
                                    onChange={(e) =>
                                      setEditingBlock((prev) =>
                                        prev ? { ...prev, markdown: e.target.value } : prev,
                                      )
                                    }
                                  />
                                  <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="outline"
                                      disabled={isRewriting}
                                      onClick={() => {
                                        setEditingBlock(null)
                                        if (editingBlock.conflict) {
                                          setError(null)
                                          void openBookById(activeBook.id, { silent: true })
                                        }
                                      }}
                                    >
                                      取消
                                    </Button>
                                    <Button
                                      type="button"
                                      size="sm"
                                      disabled={isRewriting}
                                      onClick={() => void handleSaveManualBlockEdit()}
                                    >
                                      <Save size={13} />
                                      <span>保存修改</span>
                                    </Button>
                                  </div>
                                </div>
                              ) : block.block_type === "concept" ? (
                                <div className="sn-book-paper-prose">
                                  <RichMarkdownDocument
                                    content={String(c.markdown || "")}
                                    documentKey={`book-sec-${block.id}-r${block.revision}`}
                                    onOpenSourceLink={onOpenSource}
                                  />
                                  {/* Seamless compatibility for legacy visual_kind / visual_code */}
                                  {(c.visual_kind === "mermaid" || c.visual_kind === "chart") &&
                                    Boolean(c.visual_code) && (
                                      <div className="sn-book-figure">
                                        <RichMarkdownDocument
                                          content={`\`\`\`${c.visual_kind === "chart" ? "chart" : "mermaid"}\n${String(c.visual_code).trim()}\n\`\`\``}
                                          documentKey={`book-vis-${block.id}-r${block.revision}`}
                                        />
                                      </div>
                                    )}
                                  {/* Decoupled interactive widgets: render ready widget or calm 1-click completion card */}
                                  {Array.isArray(c.widgets) &&
                                    (c.widgets as BookBlockWidget[]).map((w) => {
                                      const wKey = `${block.id}:${w.widget_id}`
                                      const isGen = generatingWidgetKey === wKey
                                      if (w.status === "ready" && w.html?.trim()) {
                                        return (
                                          <div
                                            key={w.widget_id}
                                            className="sn-book-figure sn-book-decoupled-widget"
                                            data-testid={`book-widget-ready-${w.widget_id}`}
                                          >
                                            <RichMarkdownDocument
                                              content={`\`\`\`widget\n${w.html.trim()}\n\`\`\``}
                                              documentKey={`book-w-${block.id}-${w.widget_id}-r${w.revision ?? 1}`}
                                            />
                                          </div>
                                        )
                                      }
                                      return (
                                        <div
                                          key={w.widget_id}
                                          className={`sn-book-widget-placeholder${w.status === "failed" ? " is-failed" : ""}`}
                                          data-testid={`book-widget-placeholder-${w.widget_id}`}
                                        >
                                          <div className="sn-book-widget-placeholder-copy">
                                            <span className="sn-book-widget-badge">
                                              {w.status === "failed" ? "可选微件生成未完成" : "可选互动微件"}
                                            </span>
                                            <strong>{w.title || "知识点互动演示"}</strong>
                                            {w.goal && <p>{w.goal}</p>}
                                            {w.status === "failed" && w.error && (
                                              <small className="sn-book-widget-error">{w.error}</small>
                                            )}
                                          </div>
                                          <Button
                                            type="button"
                                            size="sm"
                                            variant="secondary"
                                            disabled={Boolean(generatingWidgetKey) || !activeBook || !activeChapter}
                                            data-testid={`book-widget-generate-${w.widget_id}`}
                                            onClick={async () => {
                                              if (!activeBook || !activeChapter) return
                                              setGeneratingWidgetKey(wKey)
                                              setError(null)
                                              try {
                                                const updated = await generateStudyBookWidget(
                                                  notebookId,
                                                  activeBook.id,
                                                  activeChapter.id,
                                                  block.id,
                                                  w.widget_id,
                                                  modelSelection,
                                                )
                                                applyBookDetail(updated)
                                                setNotice(`互动微件「${w.title || w.widget_id}」已独立生成并挂回当前小节。`)
                                              } catch (err) {
                                                setError(err instanceof Error ? err.message : "生成互动微件失败")
                                              } finally {
                                                setGeneratingWidgetKey(null)
                                              }
                                            }}
                                          >
                                            {isGen ? <Loader2 size={13} className="sn-spin" /> : <Sparkles size={13} />}
                                            <span>
                                              {isGen
                                                ? "正在生成微件…"
                                                : w.status === "failed"
                                                  ? "重新生成微件"
                                                  : "一键补全微件"}
                                            </span>
                                          </Button>
                                        </div>
                                      )
                                    })}
                                  {Boolean(c.key_takeaway) && (
                                    <div className="sn-book-callout">
                                      <span className="sn-book-callout-tag">核心辨析提要</span>
                                      <div className="sn-book-callout-body">
                                        <SafeMarkdownContent content={String(c.key_takeaway)} />
                                      </div>
                                    </div>
                                  )}
                                </div>
                              ) : (
                                /* Seamless editorial rendering for legacy worked_example blocks */
                                (() => {
                                  const steps =
                                    (c.steps as Array<{ title: string; body_markdown: string }> | undefined) ?? []
                                  const revealedCount = revealedStepsMap[block.id] ?? 0
                                  const hintOpen = Boolean(revealedHintMap[block.id])
                                  const ansOpen = Boolean(revealedAnswerMap[block.id])
                                  return (
                                    <div className="sn-book-paper-prose sn-book-inline-example">
                                      <div className="sn-book-example-problem">
                                        <span className="sn-book-example-label">例题</span>
                                        <SafeMarkdownContent content={String(c.problem_markdown || "")} />
                                      </div>
                                      <div className="sn-book-example-controls">
                                        {Boolean(c.hint) && (
                                          <button
                                            type="button"
                                            className="sn-book-quiet-chip"
                                            onClick={() =>
                                              setRevealedHintMap((p) => ({ ...p, [block.id]: !p[block.id] }))
                                            }
                                          >
                                            {hintOpen ? "收起思路" : "查看思路提示"}
                                          </button>
                                        )}
                                        {steps.length > 0 && revealedCount < steps.length && (
                                          <button
                                            type="button"
                                            className="sn-book-quiet-chip is-accent"
                                            onClick={() =>
                                              setRevealedStepsMap((p) => ({
                                                ...p,
                                                [block.id]: Math.min(steps.length, (p[block.id] ?? 0) + 1),
                                              }))
                                            }
                                          >
                                            展开第 {revealedCount + 1} 步（共 {steps.length} 步）
                                          </button>
                                        )}
                                        {steps.length > 0 && revealedCount < steps.length && (
                                          <button
                                            type="button"
                                            className="sn-book-quiet-chip"
                                            onClick={() => {
                                              setRevealedStepsMap((p) => ({ ...p, [block.id]: steps.length }))
                                              setRevealedAnswerMap((p) => ({ ...p, [block.id]: true }))
                                            }}
                                          >
                                            展开完整解答
                                          </button>
                                        )}
                                        {Boolean(c.final_answer_markdown) &&
                                          (steps.length === 0 || revealedCount >= steps.length) && (
                                            <button
                                              type="button"
                                              className="sn-book-quiet-chip"
                                              onClick={() =>
                                                setRevealedAnswerMap((p) => ({ ...p, [block.id]: !p[block.id] }))
                                              }
                                            >
                                              {ansOpen ? "隐藏最终结论" : "查看最终结论"}
                                            </button>
                                          )}
                                      </div>

                                      {hintOpen && Boolean(c.hint) && (
                                        <div className="sn-book-callout">
                                          <span className="sn-book-callout-tag">思路切入</span>
                                          <div className="sn-book-callout-body">
                                            <SafeMarkdownContent content={String(c.hint)} />
                                          </div>
                                        </div>
                                      )}

                                      {revealedCount > 0 && (
                                        <ol className="sn-book-example-steps">
                                          {steps.slice(0, revealedCount).map((st, si) => (
                                            <li key={si}>
                                              <strong>{st.title}</strong>
                                              <SafeMarkdownContent content={st.body_markdown} />
                                            </li>
                                          ))}
                                        </ol>
                                      )}

                                      {ansOpen && Boolean(c.final_answer_markdown) && (
                                        <div className="sn-book-callout">
                                          <span className="sn-book-callout-tag">最终结论</span>
                                          <div className="sn-book-callout-body">
                                            <SafeMarkdownContent content={String(c.final_answer_markdown)} />
                                          </div>
                                        </div>
                                      )}
                                    </div>
                                  )
                                })()
                              )}

                              {/* Quiet Inline Personal Margin Notes (shown when toggled or when notes exist) */}
                              {noteOpen && (
                                <div className="sn-book-notes-strip" data-testid={`book-notes-${block.id}`}>
                                  <div className="sn-book-notes-head">
                                    <span>
                                      <StickyNote size={12} /> 本节随手批注
                                    </span>
                                    <button
                                      type="button"
                                      className="sn-book-notes-close"
                                      onClick={() =>
                                        setNoteOpenMap((prev) => ({ ...prev, [block.id]: false }))
                                      }
                                    >
                                      收起
                                    </button>
                                  </div>
                                  {blockNotes.map((n) => (
                                    <div key={n.id} className="sn-book-note-row">
                                      <span>{n.text}</span>
                                      <button
                                        type="button"
                                        className="sn-book-note-del"
                                        aria-label="删除批注"
                                        onClick={() => void handleDeleteBlockNote(block.id, n.id)}
                                      >
                                        <Trash2 size={11.5} />
                                      </button>
                                    </div>
                                  ))}
                                  <div className="sn-book-note-input-row">
                                    <AutoGrowTextarea
                                      className="sn-forge-input"
                                      minRows={1}
                                      maxRows={4}
                                      submitOnEnter
                                      onSubmit={() => void handleAddBlockNote(block.id)}
                                      placeholder="记一句自己的理解或考场提醒（改写本节不会丢失）…"
                                      value={noteDraftMap[block.id] || ""}
                                      onChange={(e) =>
                                        setNoteDraftMap((prev) => ({ ...prev, [block.id]: e.target.value }))
                                      }
                                    />
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="outline"
                                      onClick={() => void handleAddBlockNote(block.id)}
                                    >
                                      保存批注
                                    </Button>
                                  </div>
                                </div>
                              )}
                            </section>
                          )
                        })}
                      </div>

                      {/* Unified Collapsed-by-Default Chapter-End Study Dock (Quiz + Flashcards) */}
                      {(totalQuizCount > 0 || totalFlashcardCount > 0) && (
                        <>
                          <hr className="sn-book-end-divider" />
                          <section className="sn-book-end-dock" data-testid="book-end-study-dock">
                            <div className="sn-book-end-bar">
                              <div className="sn-book-end-tabs">
                                {totalQuizCount > 0 && (
                                  <button
                                    type="button"
                                    className={`sn-book-end-tab${endPanelTab === "quiz" ? " is-active" : ""}`}
                                    aria-expanded={endPanelTab === "quiz"}
                                    onClick={() => {
                                      setEndPanelTab((prev) => {
                                        const next = prev === "quiz" ? null : "quiz"
                                        if (next && effectiveLayout !== "scroll") {
                                          setEnsureEndDockVisibleNonce((n) => n + 1)
                                        }
                                        return next
                                      })
                                    }}
                                    data-testid="book-quiz-toggle-btn"
                                  >
                                    <span>随堂轻测</span>
                                    <span className="sn-book-end-tab-count">
                                      {answeredQuizCount > 0
                                        ? `${answeredQuizCount}/${totalQuizCount}`
                                        : `${totalQuizCount} 题`}
                                    </span>
                                    {endPanelTab === "quiz" ? (
                                      <ChevronUp size={13.5} />
                                    ) : (
                                      <ChevronDown size={13.5} />
                                    )}
                                  </button>
                                )}
                                {totalFlashcardCount > 0 && (
                                  <button
                                    type="button"
                                    className={`sn-book-end-tab${endPanelTab === "flashcards" ? " is-active" : ""}`}
                                    aria-expanded={endPanelTab === "flashcards"}
                                    onClick={() => {
                                      setEndPanelTab((prev) => {
                                        const next = prev === "flashcards" ? null : "flashcards"
                                        if (next && effectiveLayout !== "scroll") {
                                          setEnsureEndDockVisibleNonce((n) => n + 1)
                                        }
                                        return next
                                      })
                                    }}
                                    data-testid="book-flashcards-toggle-btn"
                                  >
                                    <span>重点记忆卡</span>
                                    <span className="sn-book-end-tab-count">
                                      {totalFlashcardCount} 张
                                    </span>
                                    {endPanelTab === "flashcards" ? (
                                      <ChevronUp size={13.5} />
                                    ) : (
                                      <ChevronDown size={13.5} />
                                    )}
                                  </button>
                                )}
                              </div>
                            </div>

                            {endPanelTab === "quiz" && totalQuizCount > 0 && (
                              <div
                                className="sn-book-end-body"
                                data-testid="book-block-checkpoint_quiz"
                              >
                                {quizBlocks.map((block) => {
                                  const questions =
                                    (block.content?.questions as Array<{
                                      id: string
                                      question_type: string
                                      stem: string
                                      options: string[]
                                      answer: string
                                      explanation: string
                                      knowledge_point: string
                                    }> | undefined) ?? []
                                  return (
                                    <div key={block.id} className="sn-book-quiz-list">
                                      {questions.map((q, qi) => {
                                        const qKey = `${block.id}:${q.id}`
                                        const pickKey = activeBook.id + ":" + qKey
                                        const draft = picks[pickKey]
                                        const saved = activeBook.reader_state.quiz_answers?.[qKey]
                                        const correctIndex = bookAnswerIndex(q.options || [], q.answer, q.question_type)
                                        // Derive the displayed result from the selected option for older misgraded records.
                                        const selectedIndex = saved ? q.options?.indexOf(saved.selected) : -1
                                        const ansState = saved && selectedIndex >= 0
                                          ? { ...saved, is_correct: correctIndex < 0 ? undefined : selectedIndex === correctIndex }
                                          : saved
                                        const isSavedMistake = (
                                          activeBook.reader_state.saved_mistakes || []
                                        ).includes(qKey)
                                        const twoCol = shouldUseTwoColQuizOptions(q.options || [])
                                        return (
                                          <div key={q.id} className="sn-book-quiz-item">
                                            <div className="sn-book-quiz-stem">
                                              <span className="sn-mono sn-book-quiz-num">
                                                {qi + 1}.
                                              </span>
                                              <SafeMarkdownContent content={q.stem} />
                                            </div>
                                            {q.options && q.options.length > 0 ? (
                                              <div
                                                className={`sn-book-quiz-opts ${twoCol ? "is-two-col" : "is-one-col"}`}
                                                data-testid={`book-quiz-opts-${q.id}`}
                                              >
                                                {q.options.map((opt, oi) => {
                                                  const isPicked = (ansState?.selected ?? draft) === opt
                                                  const isRightOpt =
                                                    ansState?.revealed &&
                                                    oi === correctIndex
                                                  const isWrongPicked =
                                                    ansState?.revealed &&
                                                    isPicked &&
                                                    ansState.is_correct === false
                                                  return (
                                                    <button
                                                      key={oi}
                                                      type="button"
                                                      className={`sn-book-quiz-opt${isPicked ? " is-picked" : ""}${isRightOpt ? " is-right" : ""}${isWrongPicked ? " is-wrong" : ""}`}
                                                      aria-pressed={isPicked}
                                                      disabled={savingQuiz || !!ansState?.revealed}
                                                      onClick={() => {
                                                        if (instant) void handleAnswerQuiz(block.id, q.id, opt,
                                                          correctIndex < 0 ? undefined : oi === correctIndex)
                                                        else setPicks(prev => ({ ...prev, [pickKey]: opt }))
                                                      }}
                                                    >
                                                      <span className="sn-book-quiz-opt-body">
                                                        <SafeMarkdownContent content={opt} />
                                                      </span>
                                                      {isRightOpt && (
                                                        <span className="sn-book-quiz-opt-mark">
                                                          ✓
                                                        </span>
                                                      )}
                                                      {isWrongPicked && (
                                                        <span className="sn-book-quiz-opt-mark">
                                                          ✕
                                                        </span>
                                                      )}
                                                    </button>
                                                  )
                                                })}
                                              </div>
                                            ) : (
                                              <section className="sn-essay">
                                                <label>我的答案
                                                  <textarea className="sn-study-text"
                                                    value={ansState?.selected ?? draft ?? ""}
                                                    disabled={savingQuiz} readOnly={!!ansState?.revealed}
                                                    maxLength={8000} placeholder="先写下你的思路，再核对参考答案。"
                                                    onChange={e => {
                                                      const text = e.target.value
                                                      setPicks(prev => ({ ...prev, [pickKey]: text }))
                                                    }} />
                                                </label>
                                                {quizFailure === pickKey && (
                                                  <div role="alert" className="sn-book-quiz-error">练习作答未保存，请重新提交。</div>
                                                )}
                                                {!ansState?.revealed && (
                                                  <Button type="button" size="sm" variant="outline"
                                                    disabled={savingQuiz || !draft?.trim()}
                                                    onClick={() => void handleAnswerQuiz(block.id, q.id, draft.trim())}>
                                                    核对参考答案
                                                  </Button>
                                                )}
                                              </section>
                                            )}

                                            {quizFailure === pickKey && !!q.options?.length && (
                                              <div role="alert" className="sn-book-quiz-error">练习作答未保存，请重新提交。</div>
                                            )}
                                            {!instant && !ansState?.revealed && !!q.options?.length && (
                                              <Button type="button" disabled={!draft || savingQuiz}
                                                onClick={() => void handleAnswerQuiz(block.id, q.id, draft,
                                                  correctIndex < 0 ? undefined : q.options.indexOf(draft) === correctIndex)}>
                                                确认答案
                                              </Button>
                                            )}
                                            {ansState?.revealed && (
                                              <div
                                                className={`sn-book-quiz-result${ansState.is_correct == null ? "" : ansState.is_correct ? " is-ok" : " is-miss"}`}
                                              >
                                                <div className="sn-book-quiz-result-head">
                                                  <strong>
                                                    {ansState.is_correct == null ? "参考答案"
                                                      : (q.options?.length ? "" : "自评 · ") +
                                                        (ansState.is_correct ? "✓ 回答正确" : "✕ 回答错误")}
                                                  </strong>
                                                  <button
                                                    type="button"
                                                    className={`sn-book-manual-save-btn${isSavedMistake ? " is-saved" : ""}`}
                                                    disabled={
                                                      savingMistakeKey === qKey || isSavedMistake
                                                    }
                                                    onClick={() =>
                                                      void handleManualSaveMistake(
                                                        block.id,
                                                        q.id,
                                                        ansState.selected || "",
                                                        ansState.is_correct,
                                                      )
                                                    }
                                                    data-testid={`book-save-mistake-${q.id}`}
                                                  >
                                                    {isSavedMistake ? (
                                                      <>
                                                        <Check size={12} /> {ansState.is_correct === true ? "已收藏好题" : "已入错题本"}
                                                      </>
                                                    ) : (
                                                      <>
                                                        <BookmarkPlus size={12} /> {ansState.is_correct === true ? "+ 收藏好题" : "+ 手动加入错题本"}
                                                      </>
                                                    )}
                                                  </button>
                                                </div>
                                                {(!q.options?.length || !ansState.is_correct) && (
                                                  <SafeMarkdownContent content={q.answer}/>
                                                )}
                                                {q.explanation && (
                                                  <div className="sn-book-quiz-explain">
                                                    <SafeMarkdownContent content={q.explanation} />
                                                  </div>
                                                )}
                                                {!q.options?.length && ansState.is_correct == null && ansState.selected !== "(已自评)" && (
                                                  <div className="sn-study-row" role="group" aria-label="简答自评">
                                                    <span>等待自评</span>
                                                    <Button type="button" variant="outline" disabled={savingQuiz}
                                                      onClick={() => void handleAnswerQuiz(block.id, q.id, ansState.selected, false)}>未答对</Button>
                                                    <Button type="button" disabled={savingQuiz}
                                                      onClick={() => void handleAnswerQuiz(block.id, q.id, ansState.selected, true)}>我答对了</Button>
                                                  </div>
                                                )}
                                              </div>
                                            )}
                                          </div>
                                        )
                                      })}
                                    </div>
                                  )
                                })}
                              </div>
                            )}

                            {endPanelTab === "flashcards" && totalFlashcardCount > 0 && (
                              <div
                                className="sn-book-end-body"
                                data-testid="book-flashcards-drawer"
                              >
                                <div className="sn-book-fc-toolbar">
                                  <span className="sn-book-fc-toolbar-hint">
                                    共 {totalFlashcardCount} 张记忆卡 · 点击卡片翻面自测
                                  </span>
                                  <div className="sn-book-fc-toolbar-actions">
                                    <button
                                      type="button"
                                      className="sn-book-manual-save-btn"
                                      onClick={() => handleFlipAllChapterFlashcards(true)}
                                    >
                                      全部翻看
                                    </button>
                                    <button
                                      type="button"
                                      className="sn-book-manual-save-btn"
                                      onClick={() => handleFlipAllChapterFlashcards(false)}
                                    >
                                      全部复位
                                    </button>
                                    <button
                                      type="button"
                                      className="sn-book-manual-save-btn"
                                      disabled={savingAllCards}
                                      onClick={() => void handleSaveAllChapterFlashcards()}
                                      data-testid="book-save-all-cards-btn"
                                    >
                                      {savingAllCards ? "收录中…" : "+ 全部加入闪卡盒"}
                                    </button>
                                  </div>
                                </div>
                                <div className="sn-book-fc-drawer">
                                  {flashcardBlocks.map((block) => {
                                    const cards =
                                      (block.content?.cards as Array<{
                                        id: string
                                        card_type: string
                                        front: string
                                        back: string
                                        hint: string
                                      }> | undefined) ?? []
                                    return cards.map((card) => {
                                      const cKey = `${block.id}:${card.id}`
                                      const flipped = Boolean(flippedCardMap[cKey])
                                      const isSavedCard = (
                                        activeBook.reader_state.saved_flashcards || []
                                      ).includes(cKey)
                                      return (
                                        <div
                                          key={card.id}
                                          className={`sn-book-fc-card${flipped ? " is-flipped" : ""}`}
                                        >
                                          <div
                                            className="sn-book-fc-face" aria-pressed={flipped}
                                            role="button"
                                            tabIndex={0}
                                            onClick={() => {
                                              if (hasActiveTextSelection()) return
                                              setFlippedCardMap((p) => ({
                                                ...p,
                                                [cKey]: !p[cKey],
                                              }))
                                            }}
                                            onKeyDown={(e) => {
                                              if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
                                                const faces = Array.from(e.currentTarget.closest(".sn-book-fc-card")?.parentElement
                                                  ?.querySelectorAll<HTMLElement>(".sn-book-fc-face") ?? [])
                                                faces[faces.indexOf(e.currentTarget) + (e.key === "ArrowRight" ? 1 : -1)]?.focus()
                                                e.preventDefault()
                                              }
                                              if (!e.repeat && (e.key === "Enter" || e.key === " ")) {
                                                e.preventDefault()
                                                setFlippedCardMap((p) => ({
                                                  ...p,
                                                  [cKey]: !p[cKey],
                                                }))
                                              }
                                            }}
                                          >
                                            <div className="sn-book-fc-leaf" data-flipped={flipped}>
                                              <div className="sn-book-fc-side is-front" aria-hidden={flipped} inert={flipped}>
                                                <span className="sn-book-fc-tag">
                                                  {card.card_type === "cloze"
                                                    ? "挖空卡 · 点击翻面"
                                                    : "记忆卡 · 点击翻面"}
                                                </span>
                                                <div className="sn-book-fc-text">
                                                  <SafeMarkdownContent
                                                    content={formatFlashcardFace(card.front, false)}
                                                  />
                                                </div>
                                              </div>
                                              <div className="sn-book-fc-side is-back" aria-hidden={!flipped} inert={!flipped}>
                                                <span className="sn-book-fc-tag">答案</span>
                                                <div className="sn-book-fc-text">
                                                  <SafeMarkdownContent
                                                    content={formatFlashcardFace(card.back, true)}
                                                  />
                                                </div>
                                              </div>
                                            </div>
                                          </div>
                                          <div className="sn-book-fc-foot">
                                            <button
                                              type="button"
                                              className="sn-book-fc-flip-btn"
                                              onClick={() =>
                                                setFlippedCardMap((p) => ({
                                                  ...p,
                                                  [cKey]: !p[cKey],
                                                }))
                                              }
                                            >
                                              <RotateCw size={11.5} />
                                              <span>{flipped ? "看题面" : "翻看答案"}</span>
                                            </button>
                                            <button
                                              type="button"
                                              className={`sn-book-manual-save-btn${isSavedCard ? " is-saved" : ""}`}
                                              disabled={savingCardKey === cKey || isSavedCard}
                                              onClick={() =>
                                                void handleManualSaveFlashcard(block.id, card.id)
                                              }
                                              data-testid={`book-save-card-${card.id}`}
                                            >
                                              {isSavedCard ? (
                                                <>
                                                  <Check size={11.5} /> 已入闪卡盒
                                                </>
                                              ) : (
                                                <>+ 加入闪卡盒</>
                                              )}
                                            </button>
                                          </div>
                                        </div>
                                      )
                                    })
                                  })}
                                </div>
                              </div>
                            )}
                          </section>
                        </>
                      )}

                      {/* Symmetrical Minimal Book Footer: Chapter Read/Doubt Status + Sources + Prev/Next */}
                      <footer className="sn-book-paper-footer">
                        <div className="sn-book-footer-status-row">
                          <div className="sn-book-footer-status-btns">
                            <button
                              type="button"
                              className={`sn-book-status-chip${isCurrentChapterCompleted ? " is-done" : ""}`}
                              onClick={() => void handleToggleChapterComplete(activeChapter.id)}
                              data-testid="book-footer-complete-btn"
                            >
                              <CheckCircle2 size={13.5} />
                              <span>{isCurrentChapterCompleted ? "本章已读完" : "标记本章已读"}</span>
                            </button>
                            <button
                              type="button"
                              className={`sn-book-status-chip${isCurrentChapterDoubtful ? " is-doubt" : ""}`}
                              onClick={() => void handleToggleChapterDoubt(activeChapter.id)}
                              data-testid="book-footer-doubt-btn"
                            >
                              <HelpCircle size={13.5} />
                              <span>{isCurrentChapterDoubtful ? "已标存疑（点此取消）" : "标记本章存疑"}</span>
                            </button>
                          </div>

                          {evidenceCount > 0 && (
                            <button
                              type="button"
                              className="sn-book-source-pill"
                              aria-expanded={sourcesOpen}
                              onClick={() => setSourcesOpen((v) => !v)}
                            >
                              <span>来源 · {evidenceCount} 处</span>
                              {sourcesOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                            </button>
                          )}
                        </div>

                        {isCurrentChapterDoubtful && (
                          <div
                            className="sn-book-doubt-memo-bar"
                            data-testid="book-doubt-memo-bar"
                          >
                            <HelpCircle size={14} style={{ color: "#d97706", flexShrink: 0 }} />
                            <AutoGrowTextarea
                              minRows={1}
                              maxRows={4}
                              maxLength={240}
                              submitOnEnter
                              onSubmit={() => void handleSaveChapterDoubtMemo(activeChapter.id)}
                              placeholder="可选：记一句本章还没搞懂的地方（会显示在左侧目录方便回头复盘）"
                              value={doubtMemoDraft}
                              onChange={(e) => setDoubtMemoDraft(e.target.value)}
                              data-testid="book-doubt-memo-input"
                            />
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              onClick={() => void handleSaveChapterDoubtMemo(activeChapter.id)}
                              data-testid="book-doubt-memo-save-btn"
                            >
                              保存备忘
                            </Button>
                          </div>
                        )}

                        {sourcesOpen && evidenceCount > 0 && (
                          <ChapterCitations key={activeChapter.id} evidence={chapterEvidence} notebookId={notebookId}
                            references={chapterSourceRefs} onOpenSource={onOpenSource} />
                        )}

                        {(prevChapter || nextChapter) && (
                          <nav className="sn-book-chapter-nav" aria-label="章节翻页">
                            {prevChapter ? (
                              <button
                                type="button"
                                className="sn-book-nav-btn"
                                onClick={() => handleSelectChapter(prevChapter.id)}
                              >
                                <ArrowLeft size={14} />
                                <span>
                                  <small>上一章</small>
                                  <strong>
                                    第 {prevChapter.chapter_index} 章 · {prevChapter.title}
                                  </strong>
                                </span>
                              </button>
                            ) : (
                              <span />
                            )}
                            {nextChapter && (
                              <button
                                type="button"
                                className="sn-book-nav-btn is-next"
                                onClick={() => handleSelectChapter(nextChapter.id)}
                              >
                                <span>
                                  <small>下一章</small>
                                  <strong>
                                    第 {nextChapter.chapter_index} 章 · {nextChapter.title}
                                  </strong>
                                </span>
                                <ArrowRight size={14} />
                              </button>
                            )}
                          </nav>
                        )}
                      </footer>
                    </>
                  )}
                  </>
                ) : null

                if (effectiveLayout === "scroll" || !activeChapter) {
                  return (
                    <main
                      className="sn-book-paper-stage"
                      ref={attachChapter}
                      data-testid="book-scroll-stage"
                      data-effective-layout="scroll"
                    >
                      {chapterInnerNode && (
                        <article className="sn-book-paper" data-testid="book-chapter-sheet">
                          {chapterInnerNode}
                        </article>
                      )}
                    </main>
                  )
                }

                return (
                  <BookPaginatedReader
                    bookId={activeBook.id}
                    chapterId={activeChapter.id}
                    chapterIndex={activeChapter.chapter_index}
                    chapterTitle={activeChapter.title}
                    chapterStatus={activeChapter.status}
                    effectiveLayout={effectiveLayout}
                    stageWidth={stageSize.width}
                    stageHeight={stageSize.height}
                    effect={readerPrefs.effect}
                    speed={readerPrefs.speed}
                    hasPrevChapter={Boolean(prevChapter)}
                    hasNextChapter={Boolean(nextChapter)}
                    prevChapterLabel={prevChapter?.title}
                    nextChapterLabel={nextChapter?.title}
                    jumpToLastPageNonce={jumpToLastPageNonce}
                    scrollToBlockRequest={scrollToBlockRequest}
                    ensureEndDockVisibleNonce={ensureEndDockVisibleNonce}
                    onGoPrevChapter={() => {
                      if (prevChapter) handleSelectChapter(prevChapter.id, { jumpToLastPage: true })
                    }}
                    onGoNextChapter={() => {
                      if (nextChapter) handleSelectChapter(nextChapter.id)
                    }}
                    onPageTurned={() => setPageTurnNonce((n) => n + 1)}
                    stageRef={readerScrollRef}
                  >
                    {chapterInnerNode}
                  </BookPaginatedReader>
                )
              })()}
            </div>

            {/* Floating Selection Toolbar (scoped to reading canvas) */}
            {activeChapter && activeChapter.status === "ready" && (
              <BookSelectionBar
                containerRef={readerScrollRef}
                notebookId={notebookId}
                bookTitle={activeBook.title}
                chapterIndex={activeChapter.chapter_index}
                chapterTitle={activeChapter.title}
                getBlockInfo={getBlockInfoForSelection}
                dismissKey={`${selectedChapterId ?? ""}:${effectiveLayout}:${pageTurnNonce}`}
                onAskCompanion={(ctx) => setCompanionCtx(ctx)}
                onSaveToNote={(ctx) =>
                  setSaveNoteDraft({
                    title: `《${activeBook.title}》第 ${activeChapter.chapter_index} 章 · 核心考点`,
                    markdown: `> 摘录自《${activeBook.title}》第 ${activeChapter.chapter_index} 章《${activeChapter.title}》${ctx.sectionTitle ? ` · ${ctx.sectionTitle}` : ""}\n\n${ctx.text}`,
                  })
                }
                onRewriteSection={handleSelectionRewriteSection}
                onBookmarkSaved={() => {
                  setNotice("已加入本课收藏夹。")
                  onForgeDataChanged?.()
                }}
              />
            )}

            {/* Floating Right-Edge Single-Round Side Companion Q&A (NEVER reflows the paper sheet!) */}
            {companionCtx && activeChapter && (
              <BookSideCompanion
                notebookId={notebookId}
                bookId={activeBook.id}
                bookTitle={activeBook.title}
                chapterId={activeChapter.id}
                chapterIndex={activeChapter.chapter_index}
                chapterTitle={activeChapter.title}
                selectedText={companionCtx.text}
                sectionTitle={companionCtx.sectionTitle}
                sectionMarkdown={companionCtx.sectionMarkdown}
                modelSelection={effectiveBookModelSelection}
                initialCompanionConvId={companionConvId}
                onClose={() => setCompanionCtx(null)}
                onSaveToNote={(draft) => setSaveNoteDraft(draft)}
                onOpenConversationById={onOpenConversationById}
                onCompanionConversationReady={(cid) => {
                  if (!activeBook) return
                  const updated: BookDetailItem = {
                    ...activeBook,
                    meta: { ...activeBook.meta, companion_conversation_id: cid },
                  }
                  bookDetailCache.set(updated.id, updated)
                  setActiveBook(updated)
                }}
              />
            )}
          </div>
        </div>
      )}

      {/* Batch Selective Chapter Compile Modal */}
      {batchCompileOpen && activeBook && (
        <div
          className="sn-book-batch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="选择要批量编排的章节"
          data-testid="book-batch-compile-modal"
          onClick={() => setBatchCompileOpen(false)}
        >
          <div className="sn-book-batch-dialog" onClick={(e) => e.stopPropagation()}>
            <div className="sn-book-batch-head">
              <div>
                <h4>批量编排章节 · {activeBook.title}</h4>
                <p>默认沿用本书上次实际使用的模型与推理档位；每编完一章即可立刻点开阅读。</p>
              </div>
              <button
                type="button"
                className="sn-book-alert-dismiss"
                aria-label="关闭"
                onClick={() => setBatchCompileOpen(false)}
              >
                ✕
              </button>
            </div>

            <div className="sn-book-batch-model-row">
              <span>编排模型与档位</span>
              <ForgeModelPicker
                compact
                preferredSelection={bookPreferredModel}
                preferredKey={`batch:${activeBook.id}`}
                onChange={handleModelChange}
              />
            </div>

            <BookBudgetPreview key={JSON.stringify([activeBook.id, activeBook.revision, effectiveBookModelSelection])}
              notebook={notebookId} book={activeBook.id} selection={effectiveBookModelSelection} />
            <div className="sn-book-batch-quick-bar">
              <span>已选 {batchSelectedChapterIds.length} 章</span>
              <div className="sn-book-batch-quick-btns">
                <button
                  type="button"
                  className="sn-book-quiet-chip"
                  onClick={() =>
                    setBatchSelectedChapterIds(
                      activeBook.chapters
                        .filter((c) => c.status === "pending" || c.status === "failed")
                        .map((c) => c.id),
                    )
                  }
                >
                  全选剩余
                </button>
                <button
                  type="button"
                  className="sn-book-quiet-chip"
                  onClick={() =>
                    setBatchSelectedChapterIds(
                      activeBook.chapters
                        .filter((c) => c.status === "pending" || c.status === "failed")
                        .slice(0, 3)
                        .map((c) => c.id),
                    )
                  }
                >
                  仅前 3 章
                </button>
                <button
                  type="button"
                  className="sn-book-quiet-chip"
                  onClick={() => setBatchSelectedChapterIds([])}
                >
                  清空
                </button>
              </div>
            </div>

            <div className="sn-book-batch-list">
              {activeBook.chapters
                .filter((c) => c.status === "pending" || c.status === "failed")
                .map((ch) => {
                  const checked = batchSelectedChapterIds.includes(ch.id)
                  return (
                    <label
                      key={ch.id}
                      className={`sn-book-batch-item${checked ? " is-checked" : ""}`}
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        data-testid={`book-batch-check-${ch.chapter_index}`}
                        onChange={(e) => {
                          const on = e.target.checked
                          setBatchSelectedChapterIds((prev) =>
                            on ? Array.from(new Set([...prev, ch.id])) : prev.filter((id) => id !== ch.id),
                          )
                        }}
                      />
                      <span className="sn-mono">第 {ch.chapter_index} 章</span>
                      <span className="sn-book-batch-item-title">{ch.title}</span>
                      {ch.status === "failed" && <span className="sn-book-batch-tag is-err">上次失败</span>}
                    </label>
                  )
                })}
            </div>

            <div className="sn-book-batch-foot">
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => setBatchCompileOpen(false)}
              >
                取消
              </Button>
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={batchSelectedChapterIds.length === 0 || Boolean(activeBookCompileJob)}
                onClick={() => void handleStartBatchCompile(batchSelectedChapterIds)}
                data-testid="book-batch-compile-confirm-btn"
              >
                <Play size={13} />
                <span>开始后台编排（已选 {batchSelectedChapterIds.length} 章）</span>
              </Button>
            </div>
          </div>
        </div>
      )}

      {/* Existing Course SaveToNoteDialog reused cleanly for both selection-save & companion-save */}
      {saveNoteDraft && (
        <SaveToNoteDialog
          notebookId={notebookId}
          initialTitle={saveNoteDraft.title}
          markdown={saveNoteDraft.markdown}
          userQuestion={saveNoteDraft.userQuestion}
          onClose={() => setSaveNoteDraft(null)}
          onSaved={(_note, mode) => {
            setSaveNoteDraft(null)
            setNotice(mode === "append" ? "已追加到所选课程笔记。" : "已保存为本课新笔记。")
          }}
        />
      )}
    </div>
  )
}
