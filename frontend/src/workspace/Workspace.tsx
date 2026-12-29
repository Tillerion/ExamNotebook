import {ConversationSync,useConversationSync} from "./journal/conversationSync"
import { TabWork, WorkContext, workKey, batchTargets, closeApproved, hasTabJob, protectPreviews, type Batch } from "./tabs/tabProtection"
import { PaneActive } from "./forge/paneActive"
import { useStudyHistory } from "./useStudyHistory"
import { Sparkles as FusionStar, Library as FusionBooks, History as FusionHistory, SquarePen as FusionWrite } from "lucide-react"
import { ChatSheet } from "./journal/ChatSheet"
import { ForgeSeed } from "./forge/ForgeSourcePicker"
import { mobileOrder, COMPACT_TILE_LABELS } from "./studio/StudioPanel"
import version from "../version.json"
import {sweepEmpty,holdConversation} from "./journal/emptyConversation"
import {actions,commands,chord,Shortcuts} from "./Shortcuts"
import "./polish.css"
import "./desktop21.css"
import "./components/settingsPrimitives.css"
import { ConnectionSettings } from "../cloud/Access"
import { ensureNoteDraft } from "../cloud/drafts"
import { account, isPersonalCloud, remote, supports, apiFetch as fetch, storage as bookStorage } from "../cloud/client"
import { useChatViewport } from "./journal/useChatViewport"
import {
  lazy,
  Suspense,
  type ComponentType,
  type CSSProperties,
  type DragEvent,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
  useCallback,
  useLayoutEffect,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
} from "react"
import "./fonts.css"
import {
  CUSTOM_ACCENT_SWATCHES,
  deriveCustomAccentTokens,
  normalizeHexColor,
} from "./accentColor"
import {
  IconArchive,
  IconBookOpen,
  IconChat,
  IconChats,
  IconChevronDown,
  IconClose,
  IconEdit,
  IconFolder,
  IconMoon,
  IconMore,
  IconNote,
  IconPanelLeft,
  IconPanelRight,
  IconPin,
  IconPlus,
  IconRefresh,
  IconRestore,
  IconSettings,
  IconStudio,
  IconSun,
  IconZoomIn,
  IconZoomOut,
  SourceKindIcon,
  StudioKindIcon,
} from "./icons"
import {
  type ForgeLaunchIntent,
} from "./forge/forgeLaunchIntent"
import { fetchStorageSettings } from "./settings/storageApi"
import { buildLabel, WelcomeGuide, getWelcomeInfo, QuickStart, type GuideTarget } from "./settings/WelcomeGuide"
import { CodePaletteProvider } from "./markdown/codePaletteContext"
import { listenForProviderChanges, PROVIDER_HUB_CHANGED_EVENT } from "./settings/providerHubApi"
import { invalidateForgeModels } from "./forge/forgeModelCatalog"
import { CodePaletteSettingsCard, CodePaletteFooter } from "./settings/CodePaletteSettingsCard"
import {
  type CitationSnapshot,
  type Conversation,
} from "./journal"
import {
  branchConversation,
  buildCitationLocatorKey,
  createConversation,
  formatErrorMessage,
  listConversations,
  listNotes,
  updateConversation,
} from "./journal/api"
import {
  type AccentColor,
  clampPaneWidths,
  clampPdfFlowSize,
  DEFAULT_CUSTOM_ACCENT_HEX,
  DEFAULT_LEFT_WIDTH,
  DEFAULT_PREFERENCES,
  DEVICE_APPEARANCE_KEYS,
  DEVICE_PROFILE_LABELS,
  EXTRA_ACCENTS, READING_PAPERS, STUDY_DEFAULTS,
  DEFAULT_READING_WIDTH,
  DEFAULT_RIGHT_WIDTH,
  DEFAULT_UI_SCALE,
  getCompactBreakpointPx,
  getProfileAppearanceDefaults,
  getReadingWidthCssVars,
  MAX_LEFT_WIDTH,
  MAX_RIGHT_WIDTH,
  MIN_LEFT_WIDTH,
  MIN_RIGHT_WIDTH,
  READING_WIDTH_OPTIONS,
  RESIZER_LARGE_STEP_PX,
  RESIZER_STEP_PX,
  type ThemeMode,
} from "./preferences"
import { PdfFlowPrefContext, useWorkspacePreferences } from "./useWorkspacePreferences"
import { useForgeTools } from "./studio/useForgeTools"
import { WorkspaceScaleControl } from "./WorkspaceScaleControl"
import { useGlobalUiZoom } from "./useGlobalUiZoom"
import { CourseCache } from "./CourseCache"
import { CourseStartHub, type ForgeCourseSummary, type ForgeModuleShortcut } from "./CourseStartHub"
import {
  cancelForgeJob,
  dismissForgeJob,
  fetchForgeFeed,
  getStudyBook,
  fetchForgeSummary,
  listForgeJobs,
  retryForgeJob,
  startForgeJob,
  type ForgeFeedItem,
  type ForgeJob,
  type ForgeTutorAttachment,
  type ForgeJobKind,
  type ForgeLibraryMode,
} from "./forge/forgeApi"
import { dispatchForgeTutorPrompt, ReaderTabHost } from "./forge/ReaderSelectionToolbar"
import {
  fetchGlobalLearningSettings,
  fetchNotebookLearningSettings,
  LEARNING_SETTINGS_CHANGED_EVENT,
  type ForgeDifficulty,
  type ForgeQuizDefaults,
  loadLastSessionSnapshot,
  saveLastSessionSnapshot,
  StorageSettings,
  type StorageSettingsData,
} from "./settings"
import {
  findCachedSource,
  getCachedSources,
  listenForVaultChanges,
  subscribeSourcesCache,
} from "./sources/sourceCache"
import type {
  CitationNavigationTarget,
  CitationUnavailableDetail,
  SourceItem,
} from "./sources/types"
import {
  buildCourseStudioItems,
  parseStudioDragPayload,
  serializeStudioDragPayload,
  STUDIO_DRAG_MIME,
  type StudioItem,
  StudioItemView,
  StudioPanel,
} from "./studio"
import {
  closeTab,
  conversationTabId,
  createEmptyNotebookTabs,
  extractPinnedTabRefs,
  focusTab,
  hydratePinnedTabsForNotebook,
  loadPersistedPinnedTabs,
  moveTabByDirection,
  type NotebookTabsState,
  openEphemeralTab,
  openRegularTab,
  openSourceTabSafely,
  type PersistedPinnedTabRef,
  pinOrOpenPinnedTab,
  pinTabById,
  promoteEphemeralTab,
  savePersistedPinnedTabs,
  sourceTabId,
  type SplitDirection,
  studioTabId,
  updateTabMeta,
  type WorkspaceCenterTab,
} from "./tabs/tabModel"
import type {
  WorkspaceTabDragLayerProps,
  WorkspaceTabDrop,
  WorkspaceTabZoomAction,
  WorkspaceTabZoomBoundaryProps,
  WorkspaceTabZoomCommand,
} from "./tabs/tabInteractionContracts"
import {
  applySplitDropIntent,
  commitEnterSplitWithSelection,
  commitReplaceSplitPaneWithSelection,
  DEFAULT_SPLIT_RATIO,
  enterSplitMode,
  exitSplitMode,
  focusSplitPane,
  replaceSplitPaneTab,
  resolveSplitLayout,
  setSplitRatio,
  SPLIT_DIVIDER_PX,
  SPLIT_PANE_HEADER_PX,
  SPLIT_RESIZE_LARGE_STEP,
  SPLIT_RESIZE_STEP,
  swapSplitPanes,
  toggleSplitDirection,
} from "./tabs/splitModel"
import {
  IconArrowLeft,
  IconArrowRight,
  IconExitSplit,
  IconReplacePane,
  IconSplitHorizontal,
  IconSplitVertical,
  IconSwapPanes,
} from "./tabs/splitIcons"
import {
  SplitContentPicker,
  type SplitContentSelection,
} from "./tabs/SplitContentPicker"
import { SplitReadOnlyNoteView } from "./tabs/SplitReadOnlyNoteView"
import { usePresence } from "./usePresence"
import { WorkspaceScaleProvider } from "./workspaceScaleContext"
import "../styles/theme-v2.css"
import { SettingSwitch } from "./components"
import { GradingContext, ReadingActions, StudyPreferences, useResolvedTheme } from "./StudyPreferences"
import { getFontPreferenceCssVars } from "./fonts/fontCatalog"
import "./study.css"
import "./workspace.css"
import "./fusion.css"
import "./reader.css"
import { ReaderDeck, ReaderBar, ReaderRevealButton, TouchWorkspace, useReaderBar } from "./ReaderBar"
import { activeFusionNav, fusionLayout } from "./fusion"
import { TabletTools } from "./TabletTools"
import { MessageCircle, Settings } from "lucide-react"
import "./motion/motion.css"
import "./desktop.css"
import { CourseSearch } from "./CourseSearch"
import { ArrowLeft, Palette, GraduationCap, Keyboard, Cpu, ScanText, Blocks, Code2, School, Database, BookMarked, CircleHelp, Search } from "lucide-react"
import { House, Maximize, Minimize, Shapes } from "lucide-react"
import { HueOrbitPicker, TideRingLoader, useSlidingIndicator } from "./motion"

function LeftRailSegmentedTabs({
  activeTab,
  showNotes,
  sourcesCount,
  conversationsCount,
  hasStreamingConversation,
  onSelect,
}: {
  showNotes:boolean
  activeTab: "sources" | "conversations" | "notes"
  sourcesCount: number
  conversationsCount: number
  hasStreamingConversation: boolean
  onSelect: (tab: "sources" | "conversations" | "notes") => void
}) {
  const barRef = useRef<HTMLDivElement>(null)
  const indicator = useSlidingIndicator(barRef, activeTab)
  return (
    <div
      ref={barRef}
      className="sn-rail-seg sn-sliding-seg"
      role="tablist"
      aria-label="左侧栏模块"
    >
      {indicator.visible && (
        <span className="sn-sliding-seg-indicator" style={indicator.style} aria-hidden="true" />
      )}
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "sources"}
        className={`sn-rail-seg-btn${activeTab === "sources" ? " is-active" : ""}`}
        title="课程资料（Alt+1）"
        onClick={() => onSelect("sources")}
      >
        <span>来源</span>
        <span className="sn-rail-seg-count sn-mono">{sourcesCount}</span>
      </button>
      <button
        type="button"
        role="tab"
        aria-selected={activeTab === "conversations"}
        className={`sn-rail-seg-btn${activeTab === "conversations" ? " is-active" : ""}`}
        title="课程对话列表（Alt+2）"
        onClick={() => onSelect("conversations")}
      >
        <span>对话</span>
        <span className="sn-rail-seg-count sn-mono">{conversationsCount}</span>
        {hasStreamingConversation && (
          <span className="sn-rail-seg-dot" aria-label="有对话正在生成" />
        )}
      </button>
      {showNotes && <button type="button" role="tab" aria-label="笔记列表" aria-selected={activeTab==="notes"}
        className={`sn-rail-seg-btn${activeTab==="notes"?" is-active":""}`} onClick={()=>onSelect("notes")}>笔记</button>}
    </div>
  )
}

const SharingControl = lazy(() => import("./settings/LearningPersonalizationPanel").then(m=>({default:m.SharingControl})))
const LearningPersonalizationPanel = lazy(() => import("./settings/LearningPersonalizationPanel")
  .then(({ LearningPersonalizationPanel }) => ({ default: LearningPersonalizationPanel })))
const ParserRetrievalSettingsPanel = lazy(() => import("./settings/ParserRetrievalSettingsPanel")
  .then(({ ParserRetrievalSettingsPanel }) => ({ default: ParserRetrievalSettingsPanel })))
const ProvidersSettingsPanel = lazy(() => import("./settings/ProvidersSettingsPanel")
  .then(({ ProvidersSettingsPanel }) => ({ default: ProvidersSettingsPanel })))
const SkillsSettingsPanel = lazy(() => import("./settings/SkillsSettingsPanel")
  .then(({ SkillsSettingsPanel }) => ({ default: SkillsSettingsPanel })))
const ObsidianSettingsPanel = lazy(() => import("./obsidian/ObsidianSettingsPanel")
  .then(({ ObsidianSettingsPanel }) => ({ default: ObsidianSettingsPanel })))
import { ObsidianMountDialog } from "./obsidian/ObsidianMountDialog"
import { PlanHost } from "./forge/CreationPlan"
import { ObsidianSyncDialog } from "./obsidian/ObsidianSyncDialog"
import { CourseSkillBadge } from "./settings/CourseSkillBadge"

export interface Notebook {
  id: string
  title: string
  description: string
  archived: boolean
  created_at: string
  updated_at: string
}

export type WorkspaceTab = "reader" | "notes" | "conversations"
export type WorkspacePane = "sources" | "main" | "studio"
export type SettingsSectionId =
  | "connection"
  | "appearance"
  | "providers"
  | "parsers"
  | "personalize"
  | "skills"
  | "obsidian"
  | "storage"
  | "code" | "shortcuts" | "course" | "help"

export interface WorkspaceSlots {
  renderSources?: (ctx: {
    notebookId: string
    selectedSourceId: string | null
    refreshVersion?: number
    onSelectSource: (sourceId: string | null) => void
    onPinSource?: (sourceId: string) => void
    confirmSourceDeletion?: (ids: string[]) => boolean
    onSourceDeleted?: (sourceId: string) => void
    onOpenNote?: (noteId: string) => void
    onNotes?: () => void
    organizing?: boolean
    onOpenObsidianMount?: () => void
  }) => ReactNode
  renderReader?: (ctx: {
    notebookId: string
    sourceId: string | null
    onDirtyChange?: (dirty: boolean) => void
    citationNavigation?: CitationNavigationTarget | null
    onCitationUnavailable?: (detail: CitationUnavailableDetail) => void
  }) => ReactNode
  renderNotes?: (ctx: {
    railHost?:HTMLElement|null
    phone?:boolean
    editing?:boolean
    onEditing?:(value:boolean)=>void
    onSelected?:()=>void
    notebookId: string
    selectedNoteId?: string | null
    onNoteSaved?: () => void
    onDirtyChange?: (dirty: boolean) => void
    onOpenSource?: (sourceId: string) => void
  }) => ReactNode
  renderConversations?: (ctx: {
    notebookId: string
    refreshVersion?: number
    openConversationIds?: ReadonlySet<string>
    activeConversationId?: string | null
    onOpenConversation?: (conversation: Conversation) => void
    onPinConversation?: (conversation: Conversation) => void
    onConversationsLoaded?: (conversations: Conversation[]) => void
    onConversationRenamed?: (conversation: Conversation) => void
  }) => ReactNode
  renderConversationsDrawer?: (ctx: {
    notebookId: string
    refreshVersion?: number
    openConversationIds?: ReadonlySet<string>
    activeConversationId?: string | null
    streamingConversationIds?: ReadonlySet<string>
    onOpenConversation?: (conversation: Conversation) => void
    onOpenRegularConversation?: (conversation: Conversation) => void
    onSplitOpenConversation?: (conversation: Conversation) => void
    onConversationsLoaded?: (conversations: Conversation[]) => void
    onConversationRenamed?: (conversation: Conversation) => void
    onConversationDeleted?: (conversationId: string) => void
    onConversationMetaChanged?: (conversation: Conversation) => void
  }) => ReactNode
  renderConversationThread?: (ctx: {
    navigation?: import("./journal/types").ThreadNavigation
    notebookId: string
    conversationId: string
    conversationTitle: string
    updatedAt?: string
    onOpenHub?: () => void
    onConversationRenamed?: (conversation: Conversation) => void
    onOpenCitation?: (snapshot: CitationSnapshot, matchTerms?: readonly string[]) => void
    onConversationUpdated?: () => void
    onActiveTurnPromoted?: () => void
    onBranchFromMessage?: (payload: {
      notebookId: string
      conversationId: string
      messageId: string
    }) => void | Promise<void>
    onConversationStreamingChange?: (conversationId: string, streaming: boolean) => void
    unavailableCitationKeys?: ReadonlySet<string>
  }) => ReactNode
  renderStudio?: (ctx: {
    notebookId: string | null
    notebookTitle: string | null
    selectedSourceId: string | null
  }) => ReactNode
  renderSettings?: (ctx: {
    confirmDraftDiscard?: () => boolean
    onChanged: (settings: StorageSettingsData) => void
  }) => ReactNode
}

export interface WorkspaceProps {
  slots?: WorkspaceSlots
  initialNotebookId?: string | null
  onNotebookChange?: (notebook: Notebook | null) => void
  tabDragLayer?: ComponentType<WorkspaceTabDragLayerProps>
  tabZoomBoundary?: ComponentType<WorkspaceTabZoomBoundaryProps>
}

const API_BASE = "/api/v1"
const WORKSPACE_ACTION_HEADER = "workspace"
const MAX_TITLE_LENGTH = 120
const MAX_DESCRIPTION_LENGTH = 2000

const THEME_MODES: readonly { id: ThemeMode; label: string }[] = [
  { id: "light", label: "浅色" },
  { id: "dark", label: "深色" },
  { id: "system", label: "跟随系统" },
]

const ACCENT_OPTIONS: readonly {
  id: Exclude<AccentColor, "custom">
  label: string
  swatch: string
}[] = [
  { id: "green", label: "松青绿", swatch: "#145c52" },
  ...(Object.keys(EXTRA_ACCENTS) as (keyof typeof EXTRA_ACCENTS)[]).map(id => ({ id, ...EXTRA_ACCENTS[id] })),
  { id: "blue", label: "钴海蓝", swatch: "#2643e6" },
  { id: "purple", label: "星紫", swatch: "#623eb8" },
]

async function extractErrorMessage(
  response: Response,
  fallback: string,
): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (body && typeof body === "object" && "detail" in body) {
      const detail = (body as { detail: unknown }).detail
      if (
        detail &&
        typeof detail === "object" &&
        "message" in detail &&
        typeof (detail as { message: unknown }).message === "string"
      ) {
        return (detail as { message: string }).message
      }
      if (typeof detail === "string" && detail.trim()) {
        return detail.trim()
      }
    }
  } catch {
    // Non-JSON error body
  }
  return fallback
}

function formatTimestamp(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const yyyy = date.getFullYear()
  const mm = String(date.getMonth() + 1).padStart(2, "0")
  const dd = String(date.getDate()).padStart(2, "0")
  const hh = String(date.getHours()).padStart(2, "0")
  const min = String(date.getMinutes()).padStart(2, "0")
  return `${yyyy}-${mm}-${dd} ${hh}:${min}`
}

function sortNotebooks(items: Notebook[]): Notebook[] {
  return [...items].sort((a, b) => {
    if (a.updated_at !== b.updated_at) {
      return a.updated_at < b.updated_at ? 1 : -1
    }
    return a.id.localeCompare(b.id)
  })
}

function encodeDomIdPart(rawId: string): string {
  return rawId.replace(
    /[^a-zA-Z0-9-]/g,
    (ch) => `_${ch.codePointAt(0)?.toString(16) ?? "x"}_`,
  )
}

function handleMenuListKeyDown(
  event: KeyboardEvent<HTMLDivElement>,
  menuEl: HTMLDivElement | null,
) {
  if (!menuEl) return
  const items = Array.from(
    menuEl.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'),
  )
  if (items.length === 0) return
  const currentIdx = items.indexOf(document.activeElement as HTMLButtonElement)
  let nextIdx: number | null = null
  if (event.key === "ArrowDown") {
    nextIdx = currentIdx === -1 ? 0 : (currentIdx + 1) % items.length
  } else if (event.key === "ArrowUp") {
    nextIdx =
      currentIdx === -1
        ? items.length - 1
        : (currentIdx - 1 + items.length) % items.length
  } else if (event.key === "Home") {
    nextIdx = 0
  } else if (event.key === "End") {
    nextIdx = items.length - 1
  }
  if (nextIdx !== null) {
    event.preventDefault()
    items[nextIdx]?.focus()
  }
}

function renderCenterTabIcon(tab: WorkspaceCenterTab) {
  switch (tab.kind) {
    case "source":
      return tab.sourceKind ? (
        <SourceKindIcon kind={tab.sourceKind} size={14} />
      ) : (
        <IconBookOpen size={14} />
      )
    case "start":
      return <House size={15} color="var(--sn-accent)" />
    case "reader-empty":
      return <IconBookOpen size={14} />
    case "notes":
    case "note-readonly":
      return <IconNote size={15} style={{color: "var(--sn-accent)"}} />
    case "conversations":
      return <IconChats size={14} />
    case "conversation":
      return <IconChat size={15} style={{color: "var(--sn-icon-blue)"}} />
    case "studio":
      return <StudioKindIcon kind={tab.studioKind} size={14} />
  }
}

interface CourseFormState {
  mode: "create" | "edit"
  notebook?: Notebook
}

interface TabMenuState {
  tabId: string
  tabTitle: string
  pinned: boolean
  index: number
  totalTabs: number
  left: number
  top: number
  triggerEl: HTMLElement | null
}

interface PaneMenuState {
  paneIndex: 0 | 1
  tabId: string
  tabTitle: string
  left: number
  top: number
  triggerEl: HTMLElement | null
}

function isFusionPreview() {
  return new URLSearchParams(location.search).get("preview")==="fusion" || "__examDevPreview" in window
}

const MOBILE_PORTRAIT_QUERY =
  "(max-width: 767px) and (orientation: portrait), (pointer: coarse) and (orientation: portrait)"

interface SplitPickerState {
  notebookId: string
  mode: "enter-split" | "replace-pane"
  direction: SplitDirection
  anchorTabId?: string
  anchorPane?: 0 | 1
  targetPane?: 0 | 1
  anchorTabTitle?: string
  excludedTabId?: string | null
  otherPaneTabId?: string | null
  triggerEl: HTMLElement | null
}

export function Workspace({
  slots,
  initialNotebookId = null,
  onNotebookChange,
  tabDragLayer: TabDragLayer,
  tabZoomBoundary: TabZoomBoundary,
}: WorkspaceProps = {}) {
  useEffect(() => {
    // Drop cached and pending catalogs before any mounted picker reads them.
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, invalidateForgeModels, true)
    const unsubscribe = listenForProviderChanges()
    return () => {
      unsubscribe()
      window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, invalidateForgeModels, true)
    }
  }, [])

  const [activeNotebooks, setActiveNotebooks] = useState<Notebook[]>([])
  const [archivedNotebooks, setArchivedNotebooks] = useState<Notebook[]>([])
  const [loadingNotebooks, setLoadingNotebooks] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [refreshNonce, setRefreshNonce] = useState(0)
  const initialSessionHandled = useRef(false)

  const [selectedNotebookId, setSelectedNotebookId] = useState<string | null>(
    initialNotebookId,
  )
  const [mobilePane, setMobilePane] = useState<WorkspacePane>("main")
  const [railChoice, setLeftRailTab] = useState<"sources" | "conversations" | "notes">("sources")
  const [notesRail,setNotesRail]=useState<HTMLDivElement|null>(null)
  const [editingCourse,setEditingCourse]=useState<string|null>(null)
  const [streamingConvIdsByNotebook, setStreamingConvIdsByNotebook] = useState<
    Record<string, Record<string, true>>
  >({})
  const [cachedSourcesCount, setCachedSourcesCount] = useState<number>(0)

  const {
    prefs,
    updatePrefs,
    preferenceStatus,
    reloadPreferences,
    deviceProfile,
    copyDesktopAppearance,
    resetDeviceAppearance,
  } = useWorkspacePreferences()
  const [appearanceActionMsg, setAppearanceActionMsg] = useState<string | null>(null)
  const [copyingDesktopAppearance, setCopyingDesktopAppearance] = useState(false)
  const pdfFlowPrefValue = useMemo(
    () => ({
      flowSize: prefs.pdfFlowSize,
      setFlowSize: (next: number) => updatePrefs({ pdfFlowSize: clampPdfFlowSize(next) }),
    }),
    [prefs.pdfFlowSize, updatePrefs],
  )
  const [containerWidth, setContainerWidth] = useState<number>(() =>
    typeof window !== "undefined" && window.innerWidth > 0
      ? window.innerWidth
      : 1280,
  )
  const [resizingState, setResizingState] = useState<
    "left" | "right" | "instant" | null
  >(null)

  const [persistedPinnedByNotebook, setPersistedPinnedByNotebook] = useState<
    Record<string, PersistedPinnedTabRef[]>
  >(() => loadPersistedPinnedTabs())

  const [tabsByNotebook, setTabsByNotebook] = useState<
    Record<string, NotebookTabsState>
  >({})
  const [notesRetainedByNotebook, setNotesRetainedByNotebook] = useState<
    Record<string, boolean>
  >({})
  const [selectedSourceByNotebook, setSelectedSourceByNotebook] = useState<
    Record<string, string | null>
  >({})
  const [conversationsByNotebook, setConversationsByNotebook] = useState<
    Record<string, Record<string, Conversation>>
  >({})
  const [conversationVerifiedByNotebook, setConversationVerifiedByNotebook] =
    useState<Record<string, boolean>>({})
  const [noteVerifiedByNotebook, setNoteVerifiedByNotebook] = useState<
    Record<string, boolean>
  >({})
  const [conversationRefreshByNotebook, setConversationRefreshByNotebook] =
    useState<Record<string, number>>({})
  const [citationNavByNotebook, setCitationNavByNotebook] = useState<
    Record<string, Record<string, CitationNavigationTarget>>
  >({})
  const [unavailableCitationsByNotebook, setUnavailableCitationsByNotebook] =
    useState<Record<string, Record<string, true>>>({})
  const [creatingQuickConv, setCreatingQuickConv] = useState(false)
  const [studioDropActive, setStudioDropActive] = useState(false)

  const [switcherOpen, setSwitcherOpen] = useState(false)
  const [switcherFilter, setSwitcherFilter] = useState<"active" | "archived">(
    "active",
  )

  const [courseForm, setCourseForm] = useState<CourseFormState | null>(null)
  const [formTitle, setFormTitle] = useState("")
  const [formDescription, setFormDescription] = useState("")
  const [formError, setFormError] = useState<string | null>(null)
  const [formBusy, setFormBusy] = useState(false)

  const [archiveTarget, setArchiveTarget] = useState<Notebook | null>(null)
  const [archiveBusy, setArchiveBusy] = useState(false)
  const [archiveError, setArchiveError] = useState<string | null>(null)
  const [restoringId, setRestoringId] = useState<string | null>(null)

  const [sourcesRefreshByNotebook, setSourcesRefreshByNotebook] = useState<
    Record<string, number>
  >({})
  const [startHubSourcesByNotebook, setStartHubSourcesByNotebook] = useState<
    Record<string, SourceItem[]>
  >({})
  const [homeNotes, setHomeNotes] = useState<
    Record<string, { id: string; title: string; updated_at: string }[]>
  >({})
  const [difficultyByNotebook, setDifficultyByNotebook] = useState<
    Record<string, ForgeDifficulty>
  >({})
  const [forgeQuizDefaults, setForgeQuizDefaults] = useState<ForgeQuizDefaults>()
  const quizDefaultsRevision = useRef(0)
  const [forgeSummaryByNotebook, setForgeSummaryByNotebook] = useState<
    Record<string, ForgeCourseSummary | null>
  >({})
  const [forgeFeedByNotebook, setForgeFeedByNotebook] = useState<
    Record<string, ForgeFeedItem[]>
  >({})
  const [forgeJobsByNotebook, setForgeJobsByNotebook] = useState<
    Record<string, ForgeJob[]>
  >({})
  const [forgeLibraryOpen, setForgeLibraryOpen] = useState<{ mode: ForgeLibraryMode; nonce: number }>()
  const [forgePreview, setForgePreview] = useState<{
    notebookId: string; studioId: string; anchor: string | null; awayTo?: string
    focus: { mode: "view"; id: string | null; nonce: number }
  }>()
  const dirtyNotesNotebook = useRef<string | null>(null)
  const dirtySources = useRef(new Map<string, Set<string>>())
  useEffect(() => {
    // WebView2 FormClosing needs only two flags, never a draft or a write bridge.
    const key = "__examNotebookDrafts"
    Object.defineProperty(window, key, {
      configurable: true,
      get: () => (dirtyNotesNotebook.current ? 1 : 0) | (dirtySources.current.size ? 2 : 0),
    })
    return () => { Reflect.deleteProperty(window, key) }
  }, [])
  const confirmLeavingCourse = useCallback((id: string | null, action: string, notesOnly = false) => {
    if (!id) return true
    const notes = dirtyNotesNotebook.current === id
    const sources = !notesOnly && dirtySources.current.get(id)?.size
    if (!notes && !sources) return true
    if (notes && !ensureNoteDraft(id)) {
      return window.confirm(`本课最新笔记改动未能暂存。${sources ? "资料改动也会放弃。" : ""}取消可返回保存。确定放弃未暂存的改动并${action}？`)
    }
    if (notesOnly) return window.confirm("笔记有未保存的改动，确定关闭笔记？")
    const label = notes ? (sources ? "笔记和资料" : "笔记") : "资料"
    return window.confirm(`${label}有未保存的改动，${notes?"笔记草稿保留在当前窗口。":""}${sources?"资料改动会放弃。":""}确定${action}？`)
  }, [])
  const [forgeToasts, setForgeToasts] = useState<ForgeJob[]>([])
  const [pendingCrossCourseForgeOpen, setPendingCrossCourseForgeOpen] = useState<{
    notebookId: string
    resultKind: string
    resultId: string | null
  } | null>(null)
  const seenFinishedForgeJobsRef = useRef<Set<string>>(new Set())
  const initializedJobsNotebookRef = useRef<Set<string>>(new Set())
  const [forgeSummaryNonce, setForgeSummaryNonce] = useState(0)
  const [quizRemediationPrompt, setQuizRemediationPrompt] = useState("")
  const [historyCourse,setHistoryCourse]=useState<string>()
  const [tabQuery,setTabQuery]=useState("")
  const [tabList,setTabList]=useState(false)
  const [sourceTools,setSourceTools]=useState(false)
  useEffect(()=>{setSourceTools(false)},[selectedNotebookId,mobilePane])
  const [newForge, setNewForge] = useState<{course:string; ids:string[]}>()
  const [seedByTool, setSeedByTool] = useState<Record<string,{course:string; ids:string[]}>>({})
  useEffect(()=>{setNewForge(undefined);setSeedByTool({})},[selectedNotebookId])
  const [forgeLaunchIntent, setForgeLaunchIntent] = useState<ForgeLaunchIntent | null>(null)
  const forgeLaunchNonceRef = useRef(0)
  const [activeNoteIdByNotebook, setActiveNoteIdByNotebook] = useState<
    Record<string, string | null>
  >({})
  const [renameConvModal, setRenameConvModal] = useState<{
    notebookId: string
    conversationId: string
    initialTitle: string
  } | null>(null)
  const [renameConvDraft, setRenameConvDraft] = useState("")
  const [renameConvBusy, setRenameConvBusy] = useState(false)
  const [renameConvError, setRenameConvError] = useState<string | null>(null)

  const [focusMode, setFocusMode] = useState(false)
  useEffect(() => { setFocusMode(false) }, [selectedNotebookId])
  const [searchEntry, setSearchEntry] = useState(false)
  const [settingsQuery, setSettingsQuery] = useState("")
  const [sectionList, setSectionList] = useState(true)
  const [guideStep, setGuideStep] = useState<number | null>(null)
  const [guideTarget, setGuideTarget] = useState<GuideTarget>()
  const [welcomeChat, setWelcomeChat] = useState<string | null>(null)
  const [firstLaunch, setFirstLaunch] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [settingsSection, setSettingsSection] =
    useState<SettingsSectionId>("appearance")
  const [obsidianMountOpen, setObsidianMountOpen] = useState(false)
  const [obsidianSyncOpen, setObsidianSyncOpen] = useState(false)
  const [hexDraft, setHexDraft] = useState<string>(() => prefs.customAccentHex)
  const [hexError, setHexError] = useState<string | null>(null)
  useEffect(() => {
    setHexDraft(prefs.customAccentHex)
    setHexError(null)
  }, [prefs.customAccentHex])

  const [tabMenu, setTabMenu] = useState<TabMenuState | null>(null)
  const [paneMenu, setPaneMenu] = useState<PaneMenuState | null>(null)
  const [splitPicker, setSplitPicker] = useState<SplitPickerState | null>(null)
  const [splitEnabled, setSplitEnabled] = useState(
    () => typeof window === "undefined" || !window.matchMedia(MOBILE_PORTRAIT_QUERY).matches,
  )
  const [viewportSize, setViewportSize] = useState<{
    width: number
    height: number
  }>({ width: 0, height: 0 })
  const [splitResizing, setSplitResizing] = useState(false)
  const [zoomCommand, setZoomCommand] = useState<{
    notebookId: string
    tabId: string
    command: WorkspaceTabZoomCommand
  } | null>(null)
  const [statusNotice, setStatusNotice] = useState<string | null>(null)

  const workspaceRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const root = workspaceRef.current
    if (!root || window !== window.top) return
    root.setAttribute("data-android-settings", "")
    window.dispatchEvent(new Event("exam:android-settings"))
    return () => {
      root.removeAttribute("data-android-settings")
      window.dispatchEvent(new Event("exam:android-settings"))
    }
  }, [])
  const bodyRef = useRef<HTMLDivElement>(null)
  const mainViewportRef = useRef<HTMLDivElement>(null)
  const sourcesPaneRef = useRef<HTMLElement>(null)
  const studioPaneRef = useRef<HTMLElement>(null)
  const collapseLeftBtnRef = useRef<HTMLButtonElement>(null)
  const collapseRightBtnRef = useRef<HTMLButtonElement>(null)
  const restoreLeftBtnRef = useRef<HTMLButtonElement>(null)
  const restoreRightBtnRef = useRef<HTMLButtonElement>(null)
  const switcherRef = useRef<HTMLDivElement>(null)
  const switcherTriggerRef = useRef<HTMLButtonElement>(null)
  const settingsReturnFocusRef = useRef<HTMLElement | null>(null)
  const settingsCloseBtnRef = useRef<HTMLButtonElement>(null)
  const modalReturnFocusRef = useRef<HTMLElement | null>(null)
  const titleInputRef = useRef<HTMLInputElement>(null)
  const tabButtonRefs = useRef<Record<string, HTMLButtonElement | null>>({})
  const newConvBtnRef = useRef<HTMLButtonElement>(null)
  const tabMenuRef = useRef<HTMLDivElement>(null)
  const tabMenuFirstItemRef = useRef<HTMLButtonElement>(null)
  const paneMenuRef = useRef<HTMLDivElement>(null)
  const paneMenuFirstItemRef = useRef<HTMLButtonElement>(null)
  const panelMountOrderRef = useRef<Map<string, number>>(new Map())
  const panelMountSeqRef = useRef(0)
  const zoomCmdSeqRef = useRef(0)
  const splitDragSessionRef = useRef<{
    notebookId: string
    mode: "horizontal" | "vertical"
    startPos: number
    startRatio: number
    axisSpan: number
    minRatio: number
    maxRatio: number
  } | null>(null)

  const selectedIdRef = useRef<string | null>(selectedNotebookId)
  selectedIdRef.current = selectedNotebookId
  const citationNavByNotebookRef = useRef(citationNavByNotebook)
  citationNavByNotebookRef.current = citationNavByNotebook
  const citationNavSeqRef = useRef(0)
  const hydratedNotebooksRef = useRef<Set<string>>(new Set())

  const dragSessionRef = useRef<{
    side: "left" | "right"
    startX: number
    startRenderedWidth: number
  } | null>(null)
  const instantResizeTimerRef = useRef<number | null>(null)
  const quickConvAbortRef = useRef<AbortController | null>(null)
  const quickList = useRef<AbortController | null>(null)
  const pendingCreates = useRef(new Map<string, Promise<Conversation>>())
  const [opening, setOpening] = useState<{course:string, failed:boolean} | null>(null)
  const resetQuickRequests = useCallback(() => {
    quickList.current?.abort()
    quickList.current = null
    quickConvAbortRef.current?.abort()
    quickConvAbortRef.current = null
    setCreatingQuickConv(false)
    setOpening(null)
  }, [])
  // Includes create, archive, restore and initial selection, not just the switcher.
  useLayoutEffect(resetQuickRequests, [selectedNotebookId, resetQuickRequests])

  const courseDialogTitleId = useId()
  const courseTitleInputId = useId()
  const courseDescInputId = useId()
  const archiveDialogTitleId = useId()
  const settingsDialogTitleId = useId()
  const settingsIdPrefix = useId()
  const colorPickerId = useId()
  const hexInputId = useId()
  const hexErrorId = useId()
  const tabsIdPrefix = useId()

  const settingsPresence = usePresence(settingsOpen, 180)
  const courseFormPresence = usePresence(Boolean(courseForm), 170)
  const archivePresence = usePresence(Boolean(archiveTarget), 170)
  const lastCourseFormRef = useRef<CourseFormState | null>(null)
  if (courseForm) {
    lastCourseFormRef.current = courseForm
  }
  const activeCourseFormView = courseForm ?? lastCourseFormRef.current
  const lastArchiveTargetRef = useRef<Notebook | null>(null)
  if (archiveTarget) {
    lastArchiveTargetRef.current = archiveTarget
  }
  const activeArchiveView = archiveTarget ?? lastArchiveTargetRef.current

  const selectedNotebook = useMemo(() => {
    if (!selectedNotebookId) return null
    return (
      activeNotebooks.find((n) => n.id === selectedNotebookId) ??
      archivedNotebooks.find((n) => n.id === selectedNotebookId) ??
      null
    )
  }, [activeNotebooks, archivedNotebooks, selectedNotebookId])

  const isActiveCourseSelected =
    selectedNotebook !== null && !selectedNotebook.archived

  const [previewDevice,setPreviewDevice] = useState(isFusionPreview)
  useEffect(()=>{
    const sync = () => setPreviewDevice(isFusionPreview())
    window.addEventListener("popstate",sync)
    window.addEventListener("pageshow",sync)
    return ()=>{
      window.removeEventListener("popstate",sync)
      window.removeEventListener("pageshow",sync)
    }
  },[])
  const touchDevice = !("__examNotebookDesktop" in window) && navigator.maxTouchPoints > 0 &&
    (window.matchMedia("(pointer: coarse)").matches || /Android|iPhone|iPad/.test(navigator.userAgent))
  const detectedLayout = fusionLayout(containerWidth, touchDevice, previewDevice)
  const [tabletMode,setTabletMode]=useState(()=>{
    try{
      const scoped = bookStorage("localStorage")
      const existing = scoped.getItem("fusion-tablet-layout")
      if (existing === "auto" || existing === "dual" || existing === "single") return existing
      const legacy = window.localStorage.getItem("fusion-tablet-layout")
      if (legacy === "auto" || legacy === "dual" || legacy === "single") {
        scoped.setItem("fusion-tablet-layout", legacy)
        if (remote) {
          try { window.localStorage.removeItem("fusion-tablet-layout") } catch {/* ignore */}
        }
        return legacy
      }
      return "auto"
    }catch{return "auto"}
  })
  const preferDual=tabletMode==="dual" && containerWidth>=840 && detectedLayout!=="desktop"
  const fusion=preferDual ? "tablet" : detectedLayout
  const tablet = tabletMode!=="single" && fusion==="tablet"
  const [audioPlayer,setAudioPlayer]=useState<HTMLAudioElement>()
  useEffect(()=>{
    const play=(event:Event)=>{
      const node=event.target
      if (node instanceof HTMLAudioElement && node.closest(".sn-audio-player-card")) {
        if(audioPlayer && audioPlayer!==node)audioPlayer.pause()
        setAudioPlayer(node)
      }
    }
    document.addEventListener("play",play,true)
    return ()=>document.removeEventListener("play",play,true)
  },[audioPlayer])
  useEffect(()=>()=>{audioPlayer?.pause()},[audioPlayer,selectedNotebookId])
  const [expanded, setExpanded] = useState<number | null>(null)
  useEffect(() => {
    const exit = (e: globalThis.KeyboardEvent) => { if (e.key === "Escape") setExpanded(null) }
    window.addEventListener("keydown", exit)
    return () => window.removeEventListener("keydown", exit)
  }, [])
  const compactLayout = fusion !== "desktop" || containerWidth < getCompactBreakpointPx(prefs.uiScale)
  const leftRailTab=compactLayout&&railChoice==="notes"?"sources":railChoice
  const currentNotebookTabs: NotebookTabsState = useMemo(() => {
    if (!selectedNotebook || selectedNotebook.archived) {
      return createEmptyNotebookTabs(selectedNotebook?.id ?? "")
    }
    return (
      tabsByNotebook[selectedNotebook.id] ??
      createEmptyNotebookTabs(selectedNotebook.id)
    )
  }, [selectedNotebook, tabsByNotebook])

  const activeZoomCommand =
    zoomCommand?.notebookId === selectedNotebook?.id ? zoomCommand : null

  useEffect(() => {
    if (
      zoomCommand &&
      (!activeZoomCommand ||
        !currentNotebookTabs.tabs.some((tab) => tab.id === zoomCommand.tabId))
    ) {
      setZoomCommand((current) => (current === zoomCommand ? null : current))
    }
  }, [activeZoomCommand, currentNotebookTabs.tabs, zoomCommand])

  const activeTab: WorkspaceCenterTab | null = useMemo(() => {
    if (!currentNotebookTabs.activeTabId) return null
    return (
      currentNotebookTabs.tabs.find(
        (t) =>
          t.id === currentNotebookTabs.activeTabId &&
          t.notebookId === currentNotebookTabs.notebookId,
      ) ?? null
    )
  }, [currentNotebookTabs])

  // Use the newest available textbook in this course. Keep only its directory.
  const homeBook = selectedNotebook && !selectedNotebook.archived
    ? forgeFeedByNotebook[selectedNotebook.id]?.find(item => item.kind === "study_book") : undefined
  const [outline, setOutline] = useState<{
    course: string; book: string; chapters: { id: string; title: string; read: boolean }[]; last: string | null
  }>()
  const [chapterJump, setChapterJump] = useState<{ course: string; book: string; chapter: string }>()
  const homeVisible = !activeTab || activeTab.kind === "start"
  useEffect(() => {
    const course = selectedNotebook?.id
    const book = homeBook?.id
    if (!course || !book) { setOutline(undefined); return }
    let disposed = false
    void getStudyBook(course, book).then(detail => {
      if (disposed || detail.notebook_id !== course || detail.id !== book) return
      const completed = new Set(detail.reader_state.completed_chapters)
      setOutline({ course, book, last: detail.reader_state.last_chapter_id,
        chapters: detail.chapters.filter(ch => ch.status !== "skipped")
          .map(ch => ({ id: ch.id, title: ch.title, read: completed.has(ch.id) })) })
    }).catch(() => { if (!disposed) setOutline(undefined) })
    return () => { disposed = true }
  }, [selectedNotebook?.id, homeBook?.id, homeBook?.updated_at, homeVisible])
  const directory = outline && outline.course === selectedNotebook?.id && outline.book === homeBook?.id ? outline : undefined
  const lastChapter = directory?.chapters.find(ch => ch.id === directory.last)
  const selectedSourceId = useMemo(() => {
    if (!selectedNotebook || selectedNotebook.archived) return null
    if (activeTab?.kind === "source") {
      return activeTab.sourceId
    }
    return selectedSourceByNotebook[selectedNotebook.id] ?? null
  }, [activeTab, selectedNotebook, selectedSourceByNotebook])

  const studioItems = useMemo(
    () => buildCourseStudioItems(selectedNotebook),
    [selectedNotebook],
  )

  const openStudioItemIds = useMemo(() => {
    const ids = new Set<string>()
    for (const tab of currentNotebookTabs.tabs) {
      if (tab.kind === "studio") ids.add(tab.studioItemId)
    }
    return ids
  }, [currentNotebookTabs.tabs])

  const forgePreviewVisible = forgePreview?.notebookId === selectedNotebook?.id
    && forgePreview?.anchor === currentNotebookTabs.activeTabId
  const activeStudioItemId =
    activeTab?.kind === "studio" ? activeTab.studioItemId : null

  const openConversationIds = useMemo(() => {
    const ids = new Set<string>()
    for (const tab of currentNotebookTabs.tabs) {
      if (tab.kind === "conversation") ids.add(tab.conversationId)
    }
    return ids
  }, [currentNotebookTabs.tabs])

  const [showPlanTools, setShowPlanTools] = useState(false)
  useEffect(() => { setShowPlanTools(false) }, [activeTab?.id, forgePreview])
  const [planHost, setPlanHost] = useState<HTMLDivElement | null>(null)
  const [referenceHost, setReferenceHost] = useState<HTMLDivElement | null>(null)
  const [showChatWorkspace, setShowChatWorkspace] = useState(false)
  const activeConversationId =
    activeTab?.kind === "conversation" ? activeTab.conversationId : null

  const syncThreads = useMemo(() => {
    const ids = new Set<string>()
    if (activeConversationId) ids.add(activeConversationId)
    for (const tab of currentNotebookTabs.tabs) {
      if (tab.kind === "conversation" && currentNotebookTabs.split?.paneTabIds.includes(tab.id)) ids.add(tab.conversationId)
    }
    return ids
  }, [activeConversationId, currentNotebookTabs])
  const courseIdForSync = selectedNotebook && !selectedNotebook.archived ? selectedNotebook.id : ""
  const sync = useConversationSync(courseIdForSync, syncThreads, creatingQuickConv || renameConvBusy ||
    !!Object.keys(streamingConvIdsByNotebook[courseIdForSync] ?? {}).length)

  const clampedWidths = useMemo(
    () =>
      clampPaneWidths({
        leftWidth: prefs.leftWidth,
        rightWidth: prefs.rightWidth,
        leftCollapsed: prefs.leftCollapsed,
        rightCollapsed: prefs.rightCollapsed,
        containerWidth,
        uiScale: prefs.uiScale,
      }),
    [
      prefs.leftWidth,
      prefs.rightWidth,
      prefs.leftCollapsed,
      prefs.rightCollapsed,
      prefs.uiScale,
      containerWidth,
    ],
  )

  const theme = useResolvedTheme(prefs.themeMode)
  const customAccentTokens = useMemo(() => {
    const hex = prefs.accentColor === "custom" ? prefs.customAccentHex
      : EXTRA_ACCENTS[prefs.accentColor as keyof typeof EXTRA_ACCENTS]?.swatch
    return hex ? deriveCustomAccentTokens(hex, theme) : null
  }, [prefs.accentColor, prefs.customAccentHex, theme])

  useEffect(() => {
    if (typeof document === "undefined") return
    document.documentElement.setAttribute("data-theme", theme)
    return () => {
      document.documentElement.removeAttribute("data-theme")
    }
  }, [theme])

  const forgeTools = useForgeTools(updatePrefs)

  useEffect(() => {
    savePersistedPinnedTabs(persistedPinnedByNotebook)
  }, [persistedPinnedByNotebook])

  useEffect(() => {
    setHexDraft(prefs.customAccentHex)
    setHexError(null)
  }, [prefs.customAccentHex])

  useEffect(() => {
    const el = workspaceRef.current ?? bodyRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const measure = () => {
      if (el.clientWidth > 0) setContainerWidth(el.clientWidth)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    onNotebookChange?.(selectedNotebook)
  }, [onNotebookChange, selectedNotebook])

  useEffect(() => {
    const query = window.matchMedia(MOBILE_PORTRAIT_QUERY)
    const update = () => {
      setSplitEnabled(preferDual || !query.matches)
      if (preferDual || !query.matches) return
      setSplitPicker(null)
      setPaneMenu(null)
      splitDragSessionRef.current = null
      setSplitResizing(false)
      // Keep the split in the tab model while portrait renders only the focused pane.
    }
    update()
    query.addEventListener("change", update)
    return () => query.removeEventListener("change", update)
  }, [preferDual])

  useEffect(() => {
    if (!statusNotice) return
    const timer = window.setTimeout(() => setStatusNotice(null), 4000)
    return () => window.clearTimeout(timer)
  }, [statusNotice])

  useEffect(() => {
    return () => {
      quickList.current?.abort()
      quickConvAbortRef.current?.abort()
      if (instantResizeTimerRef.current !== null) {
        window.clearTimeout(instantResizeTimerRef.current)
      }
    }
  }, [])

  const workByTab = useRef(new Map<string, TabWork>())
  function workFor(tab: WorkspaceCenterTab) {
    const key = workKey(tab)
    let work = workByTab.current.get(key)
    if (!work) {
      work = new TabWork()
      workByTab.current.set(key, work)
    }
    return work
  }
  useEffect(() => {
    const open = new Set(Object.values(tabsByNotebook).flatMap(state => state.tabs.map(workKey)))
    for (const key of workByTab.current.keys()) if (!open.has(key)) workByTab.current.delete(key)
  }, [tabsByNotebook])

  const protectedTab = useRef<(tab: WorkspaceCenterTab) => boolean>(() => false)
  protectedTab.current = tab => {
    const id = tab.notebookId
    if (tab.pinned || workByTab.current.get(workKey(tab))?.protected) return true
    if (tab.kind === "studio") return hasTabJob(tab, forgeJobsByNotebook[id] ?? [])
    if (tab.kind === "notes") return dirtyNotesNotebook.current === id
    if (tab.kind === "source") return !!dirtySources.current.get(id)?.has(tab.sourceId)
    if (tab.kind === "conversation") {
      if (streamingConvIdsByNotebook[id]?.[tab.conversationId]) return true
      try {
        return ["sn.draft:", "sn.pending:"].some(prefix =>
          !!bookStorage("sessionStorage").getItem(prefix + id + ":" + tab.conversationId))
      } catch { return true }
    }
    return false
  }

  const applyTabMutation = useCallback(
    (
      notebookId: string,
      mutator: (current: NotebookTabsState) => NotebookTabsState,
      options?: { explicitCloseTabId?: string },
    ) => {
      setTabsByNotebook((prev) => {
        const current = prev[notebookId] ?? createEmptyNotebookTabs(notebookId)
        const next = mutator(protectPreviews(current, protectedTab.current))
        if (next === current) return prev

        const hadNotes = current.tabs.some((t) => t.kind === "notes")
        const hasNotes = next.tabs.some((t) => t.kind === "notes")
        if (hadNotes && !hasNotes) {
          const explicitNotesClose = options?.explicitCloseTabId === "notes"
          setNotesRetainedByNotebook((retainedPrev) => {
            const nextVal = !explicitNotesClose
            if (Boolean(retainedPrev[notebookId]) === nextVal) {
              return retainedPrev
            }
            return { ...retainedPrev, [notebookId]: nextVal }
          })
        } else if (hasNotes) {
          setNotesRetainedByNotebook((retainedPrev) => {
            if (!retainedPrev[notebookId]) return retainedPrev
            return { ...retainedPrev, [notebookId]: false }
          })
        }

        if (hydratedNotebooksRef.current.has(notebookId)) {
          const nextRefs = extractPinnedTabRefs(next.tabs)
          setPersistedPinnedByNotebook((persistedPrev) => {
            const prevRefs = persistedPrev[notebookId] ?? []
            if (
              prevRefs.length === nextRefs.length &&
              JSON.stringify(prevRefs) === JSON.stringify(nextRefs)
            ) {
              return persistedPrev
            }
            const copy = { ...persistedPrev }
            if (nextRefs.length === 0) {
              delete copy[notebookId]
            } else {
              copy[notebookId] = nextRefs
            }
            return copy
          })
        }

        return { ...prev, [notebookId]: next }
      })
    },
    [],
  )

  // Hydrate persisted pinned tabs ONLY once notebooks are verified from backend
  useEffect(() => {
    if (loadingNotebooks || loadError) return
    const validIds = new Set<string>([
      ...activeNotebooks.map((n) => n.id),
      ...archivedNotebooks.map((n) => n.id),
    ])

    setPersistedPinnedByNotebook((prev) => {
      let changed = false
      const next: Record<string, PersistedPinnedTabRef[]> = {}
      for (const [nbId, refs] of Object.entries(prev)) {
        if (validIds.has(nbId)) {
          next[nbId] = refs
        } else {
          changed = true
        }
      }
      return changed ? next : prev
    })

    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    if (hydratedNotebooksRef.current.has(nbId)) return
    hydratedNotebooksRef.current.add(nbId)

    const refs = persistedPinnedByNotebook[nbId]
    if (!refs || refs.length === 0) return

    const hydrated = hydratePinnedTabsForNotebook({
      notebookId: nbId,
      notebookArchived: false,
      refs,
      studioItems,
    })

    setTabsByNotebook((prev) => {
      if (prev[nbId] && prev[nbId].tabs.length > 0) return prev
      return { ...prev, [nbId]: hydrated }
    })

    const restoredRefs = extractPinnedTabRefs(hydrated.tabs)
    if (JSON.stringify(restoredRefs) !== JSON.stringify(refs)) {
      setPersistedPinnedByNotebook((prev) => {
        const copy = { ...prev }
        if (restoredRefs.length === 0) delete copy[nbId]
        else copy[nbId] = restoredRefs
        return copy
      })
    }
  }, [
    activeNotebooks,
    archivedNotebooks,
    loadError,
    loadingNotebooks,
    persistedPinnedByNotebook,
    selectedNotebook,
    studioItems,
  ])

  const reconcileSourcesForNotebook = useCallback(
    (nbId: string, list: readonly SourceItem[]) => {
      const scopedMap = new Map<string, SourceItem>()
      for (const item of list) {
        if (item.notebook_id === nbId) {
          scopedMap.set(item.id, item)
        }
      }
      setSelectedSourceByNotebook((prev) => {
        const currentSelected = prev[nbId]
        if (
          !currentSelected ||
          scopedMap.has(currentSelected) ||
          citationNavByNotebookRef.current[nbId]?.[currentSelected]
        ) {
          return prev
        }
        return { ...prev, [nbId]: null }
      })
      applyTabMutation(nbId, (current) => {
        let next = current
        for (const tab of current.tabs) {
          if (tab.kind !== "source") continue
          const hit = scopedMap.get(tab.sourceId)
          if (hit) {
            next = updateTabMeta(next, tab.id, {
              title: hit.filename,
              sourceKind: hit.kind,
            })
          } else if (!citationNavByNotebookRef.current[nbId]?.[tab.sourceId]) {
            next = closeTab(next, tab.id)
          }
        }
        return next
      })
    },
    [applyTabMutation],
  )

  // Sync document title with active course (never show legacy demo title)
  useEffect(() => {
    document.title = selectedNotebook?.title
      ? `${selectedNotebook.title} · ExamNotebook`
      : "ExamNotebook"
  }, [selectedNotebook?.title])

  // Persist last active notebook & conversation for seamless restore on next launch
  useEffect(() => {
    if (loadingNotebooks || !selectedNotebook || selectedNotebook.archived) return
    const activeTab = currentNotebookTabs.tabs.find(
      (t) => t.id === currentNotebookTabs.activeTabId,
    )
    if (activeTab && activeTab.kind === "conversation") {
      saveLastSessionSnapshot({
        notebookId: selectedNotebook.id,
        conversationId: activeTab.conversationId,
        conversationTitle: activeTab.title,
      })
    } else {
      saveLastSessionSnapshot({
        notebookId: selectedNotebook.id,
        conversationId: null,
      })
    }
  }, [selectedNotebook, currentNotebookTabs, loadingNotebooks])

  useEffect(listenForVaultChanges, [])

  // Sync open source tab titles/kinds & prune deleted source tabs when sourceCache updates
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    const cached = getCachedSources(nbId)
    if (cached) {
      reconcileSourcesForNotebook(nbId, cached)
      setStartHubSourcesByNotebook((prev) => ({ ...prev, [nbId]: cached }))
    }
    let lastReadyCount = (cached ?? []).filter((s) => s.index_status === "ready").length
    return subscribeSourcesCache(nbId, () => {
      const nextCached = getCachedSources(nbId)
      if (nextCached) {
        reconcileSourcesForNotebook(nbId, nextCached)
        setStartHubSourcesByNotebook((prev) => ({ ...prev, [nbId]: nextCached }))
        const nextReady = nextCached.filter((s) => s.index_status === "ready").length
        if (nextReady !== lastReadyCount) {
          lastReadyCount = nextReady
          if (supports("forge")) setForgeSummaryNonce((n) => n + 1)
        }
      }
    })
  }, [reconcileSourcesForNotebook, selectedNotebook])

  // Saving a note refreshes the hub notes without reloading unrelated cloud data.
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    const controller = new AbortController()
    void listNotes(nbId, controller.signal)
      .then((list) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        setHomeNotes(prev => ({ ...prev, [nbId]: list.map(({ id, title, updated_at }) => ({ id, title, updated_at })) }))
      })
      .catch(() => {})

    return () => controller.abort()
  }, [selectedNotebook, settingsOpen, forgeSummaryNonce])

  const localForgeRevision = supports("forge") ? forgeSummaryNonce : 0
  // Hydrate CourseStartHub conversations, effective difficulty and local Forge data
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    const controller = new AbortController()

    // The mounted drawer owns the list, including when its rail is hidden.
    if (!slots?.renderConversationsDrawer) void listConversations(nbId, controller.signal)
      .then((list) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        const map: Record<string, Conversation> = {}
        for (const item of list) {
          if (item.notebook_id === nbId) map[item.id] = item
        }
        setConversationsByNotebook((prev) => ({
          ...prev,
          [nbId]: { ...(prev[nbId] ?? {}), ...map },
        }))
      })
      .catch(() => {})

    const defaultsRevision = quizDefaultsRevision.current
    void fetchNotebookLearningSettings(nbId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        const eff = res.effective?.forge_default_difficulty ?? "default"
        setDifficultyByNotebook((prev) => ({ ...prev, [nbId]: eff }))
        if (quizDefaultsRevision.current === defaultsRevision) setForgeQuizDefaults(res.global_settings.forge_quiz_defaults)
      })
      .catch(() => {})

    const onLearningSettingsChanged = () => {
      void fetchNotebookLearningSettings(nbId)
        .then((res) => {
          if (selectedIdRef.current !== nbId) return
          const eff = res.effective?.forge_default_difficulty ?? "default"
          setDifficultyByNotebook((prev) => ({ ...prev, [nbId]: eff }))
          if (res.global_settings.forge_quiz_defaults) {
            quizDefaultsRevision.current += 1
            setForgeQuizDefaults(res.global_settings.forge_quiz_defaults)
          }
        })
        .catch(() => {})
    }
    window.addEventListener(LEARNING_SETTINGS_CHANGED_EVENT, onLearningSettingsChanged)

    if (supports("forge")) void fetchForgeSummary(nbId, controller.signal)
      .then((summary) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        setForgeSummaryByNotebook((prev) => ({ ...prev, [nbId]: summary }))
      })
      .catch(() => {})

    if (supports("forge")) void fetchForgeFeed(nbId, controller.signal)
      .then((feed) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        setForgeFeedByNotebook((prev) => ({ ...prev, [nbId]: feed }))
      })
      .catch(() => {})

    if (supports("forge")) void listForgeJobs(nbId, controller.signal)
      .then((jobs) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        if (!initializedJobsNotebookRef.current.has(nbId)) {
          initializedJobsNotebookRef.current.add(nbId)
          for (const j of jobs) {
            if (j.state === "completed" || j.state === "failed" || j.state === "cancelled") {
              seenFinishedForgeJobsRef.current.add(j.id)
            }
          }
        }
        setForgeJobsByNotebook((prev) => ({ ...prev, [nbId]: jobs }))
      })
      .catch(() => {})

    return () => {
      controller.abort()
      window.removeEventListener(LEARNING_SETTINGS_CHANGED_EVENT, onLearningSettingsChanged)
    }
  }, [selectedNotebook, settingsOpen, localForgeRevision])

  // Poll ALL notebooks that have active Forge background jobs (survives course switching)
  const activeForgeJobNotebookIds = useMemo(() => {
    const ids: string[] = []
    for (const [nbId, jobs] of Object.entries(forgeJobsByNotebook)) {
      if (
        jobs.some(
          (j) =>
            j.state === "queued" ||
            j.state === "collecting" ||
            j.state === "generating" ||
            j.state === "saving",
        )
      ) {
        ids.push(nbId)
      }
    }
    return ids
  }, [forgeJobsByNotebook])
  const activeForgeJobNotebookKey = activeForgeJobNotebookIds.join(",")

  useEffect(() => {
    if (!activeForgeJobNotebookKey) return
    const targetIds = activeForgeJobNotebookKey.split(",").filter(Boolean)
    const partialCounts = new Map<string, number>()
    let cancelled = false
    const timer = window.setInterval(() => {
      for (const nbId of targetIds) {
        void listForgeJobs(nbId)
          .then((jobs) => {
            if (cancelled) return
            setForgeJobsByNotebook((prev) => ({ ...prev, [nbId]: jobs }))
            const newlyFinished: ForgeJob[] = []
            let anyCompleted = false
            for (const job of jobs) {
              if (
                (job.kind === "exam_paper" || job.kind === "flashcards") &&
                job.result_count && job.state !== "completed" &&
                job.result_count > (partialCounts.get(job.id) ?? 0)
              ) {
                partialCounts.set(job.id, job.result_count)
                anyCompleted = true
              }
              if (
                (job.state === "completed" || job.state === "failed") &&
                !seenFinishedForgeJobsRef.current.has(job.id)
              ) {
                seenFinishedForgeJobsRef.current.add(job.id)
                newlyFinished.push(job)
                if (job.state === "completed") {
                  anyCompleted = true
                }
              }
            }
            if (newlyFinished.length > 0) {
              setForgeToasts((prev) => {
                const existingIds = new Set(prev.map((t) => t.id))
                const merged = [
                  ...newlyFinished.filter((t) => !existingIds.has(t.id)),
                  ...prev,
                ]
                return merged.slice(0, 4)
              })
            }
            if (anyCompleted) {
              if (selectedIdRef.current === nbId) {
                setForgeSummaryNonce((n) => n + 1)
              } else {
                void fetchForgeFeed(nbId)
                  .then((feed) => {
                    if (!cancelled) {
                      setForgeFeedByNotebook((prev) => ({ ...prev, [nbId]: feed }))
                    }
                  })
                  .catch(() => {})
              }
            }
          })
          .catch(() => {})
      }
    }, 1200)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [activeForgeJobNotebookKey])

  useEffect(() => {
    if (forgeToasts.length === 0) return
    const oldest = forgeToasts[forgeToasts.length - 1]
    const timer = window.setTimeout(() => {
      setForgeToasts((prev) => prev.filter((t) => t.id !== oldest.id))
    }, 10000)
    return () => window.clearTimeout(timer)
  }, [forgeToasts])

  // Verify restored or open conversation tabs against backend for current course
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    const hasConvTabs = currentNotebookTabs.tabs.some(
      (t) => t.kind === "conversation",
    )
    if (slots?.renderConversationsDrawer || !hasConvTabs || conversationVerifiedByNotebook[nbId]) return

    const controller = new AbortController()
    void listConversations(nbId, controller.signal)
      .then((list) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        const map: Record<string, Conversation> = {}
        for (const item of list) {
          if (item.notebook_id === nbId) {
            map[item.id] = item
          }
        }
        setConversationsByNotebook((prev) => ({
          ...prev,
          [nbId]: { ...(prev[nbId] ?? {}), ...map },
        }))
        setConversationVerifiedByNotebook((prev) => ({ ...prev, [nbId]: true }))
        applyTabMutation(nbId, (current) => {
          let next = current
          for (const tab of current.tabs) {
            if (tab.kind !== "conversation") continue
            const found = map[tab.conversationId]
            if (found) {
              next = updateTabMeta(next, tab.id, { title: found.title })
            } else {
              next = closeTab(next, tab.id)
            }
          }
          return next
        })
      })
      .catch(() => {
        // ConversationThreadView handles transient errors
      })

    return () => controller.abort()
  }, [
    applyTabMutation,
    conversationVerifiedByNotebook,
    currentNotebookTabs.tabs,
    selectedNotebook,
  ])

  // Verify restored or open read-only note tabs against backend for current course
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    const hasReadOnlyNoteTabs = currentNotebookTabs.tabs.some(
      (t) => t.kind === "note-readonly",
    )
    if (!hasReadOnlyNoteTabs || noteVerifiedByNotebook[nbId]) return

    const controller = new AbortController()
    void listNotes(nbId, controller.signal)
      .then((list) => {
        if (controller.signal.aborted || selectedIdRef.current !== nbId) return
        const map = new Map<string, string>()
        for (const item of list) {
          if (item.notebook_id === nbId) {
            map.set(item.id, item.title)
          }
        }
        setNoteVerifiedByNotebook((prev) => ({ ...prev, [nbId]: true }))
        applyTabMutation(nbId, (current) => {
          let next = current
          for (const tab of current.tabs) {
            if (tab.kind !== "note-readonly") continue
            const foundTitle = map.get(tab.noteId)
            if (foundTitle !== undefined) {
              next = updateTabMeta(next, tab.id, { title: foundTitle })
            } else {
              next = closeTab(next, tab.id)
            }
          }
          return next
        })
      })
      .catch(() => {
        // SplitReadOnlyNoteView handles transient errors
      })

    return () => controller.abort()
  }, [
    applyTabMutation,
    currentNotebookTabs.tabs,
    noteVerifiedByNotebook,
    selectedNotebook,
  ])

  // Measure center viewport dimensions for split minimum constraints & narrow fallback
  useEffect(() => {
    const el = mainViewportRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const measure = () => {
      if (el.clientWidth > 0 && el.clientHeight > 0) {
        setViewportSize((prev) =>
          prev.width === el.clientWidth && prev.height === el.clientHeight
            ? prev
            : { width: el.clientWidth, height: el.clientHeight },
        )
      }
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [isActiveCourseSelected, selectedNotebook?.id])

  // Reconcile tabMenu / paneMenu / splitPicker on course switch, archive, or tab removal
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) {
      setTabMenu(null)
      setPaneMenu(null)
      setSplitPicker(null)
      return
    }
    const nbId = selectedNotebook.id
    if (splitPicker) {
      if (
        splitPicker.notebookId !== nbId ||
        (splitPicker.mode === "enter-split" &&
          splitPicker.anchorTabId &&
          !currentNotebookTabs.tabs.some((t) => t.id === splitPicker.anchorTabId)) ||
        (splitPicker.mode === "replace-pane" && !currentNotebookTabs.split)
      ) {
        setSplitPicker(null)
      }
    }
    if (paneMenu && !currentNotebookTabs.split) {
      setPaneMenu(null)
    }
    if (tabMenu && !currentNotebookTabs.tabs.some((t) => t.id === tabMenu.tabId)) {
      setTabMenu(null)
    }
  }, [
    currentNotebookTabs.split,
    currentNotebookTabs.tabs,
    paneMenu,
    selectedNotebook,
    splitPicker,
    tabMenu,
  ])

  // Scroll active tab into view when switched, added, or viewport resized
  useEffect(() => {
    if (!activeTab) return
    const scrollActive = () => {
      const btn = tabButtonRefs.current[activeTab.id]
      if (btn && typeof btn.scrollIntoView === "function") {
        btn.scrollIntoView({ block: "nearest", inline: "nearest" })
      }
    }
    const raf = window.requestAnimationFrame(scrollActive)
    window.addEventListener("resize", scrollActive)
    return () => {
      window.cancelAnimationFrame(raf)
      window.removeEventListener("resize", scrollActive)
    }
  }, [activeTab?.id, currentNotebookTabs.tabs.length])

  // Load active and archived courses with cancellation on unmount or refresh
  useEffect(() => {
    const controller = new AbortController()
    setLoadingNotebooks(true)
    setLoadError(null)

    Promise.all([
      fetch(`${API_BASE}/notebooks`, {
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      }),
      fetch(`${API_BASE}/notebooks?archived=true`, {
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      }),
    ])
      .then(async ([activeRes, archivedRes]) => {
        if (!activeRes.ok) {
          throw new Error(
            await extractErrorMessage(
              activeRes,
              `读取课程列表失败（HTTP ${activeRes.status}）`,
            ),
          )
        }
        if (!archivedRes.ok) {
          throw new Error(
            await extractErrorMessage(
              archivedRes,
              `读取归档课程失败（HTTP ${archivedRes.status}）`,
            ),
          )
        }
        const [activeData, archivedData] = (await Promise.all([
          activeRes.json(),
          archivedRes.json(),
        ])) as [Notebook[], Notebook[]]
        return {
          active: sortNotebooks(activeData),
          archived: sortNotebooks(archivedData),
        }
      })
      .then(async ({ active, archived }) => {
        if (controller.signal.aborted) return
        const saved = initialSessionHandled.current ? null : loadLastSessionSnapshot()
        const wantedNotebook = saved && active.some((n) => n.id === saved.notebookId)
          ? saved.notebookId
          : null
        const settings = wantedNotebook
          ? await fetchGlobalLearningSettings(controller.signal).catch(() => null)
          : null
        const restoreNotebook = settings?.restore_last_session ? wantedNotebook : null
        const restoredConversation = restoreNotebook && saved?.conversationId
          ? (await listConversations(restoreNotebook, controller.signal).catch(() => []))
            .find((conversation) => conversation.id === saved.conversationId)
          : null
        if (controller.signal.aborted) return
        initialSessionHandled.current = true
        setActiveNotebooks(active)
        setArchivedNotebooks(archived)

        const currentId = selectedIdRef.current
        const exists =
          currentId !== null &&
          (active.some((n) => n.id === currentId) ||
            archived.some((n) => n.id === currentId))
        if (!exists) {
          const nextId = restoreNotebook ?? active[0]?.id ?? null
          setSelectedNotebookId(nextId)
        }
        if (restoreNotebook && restoredConversation && (!exists || currentId === restoreNotebook)) {
          applyTabMutation(restoreNotebook, (current) =>
            openEphemeralTab(current, {
              id: conversationTabId(restoredConversation.id),
              kind: "conversation",
              notebookId: restoreNotebook,
              conversationId: restoredConversation.id,
              title: restoredConversation.title,
              closable: true,
            }),
          )
        }
        setLoadingNotebooks(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setLoadError(
          err instanceof Error && err.message
            ? err.message
            : "无法连接本地服务，请稍后重试。",
        )
        setLoadingNotebooks(false)
      })

    return () => {
      controller.abort()
    }
  }, [applyTabMutation, refreshNonce])

  // Close switcher when clicking outside
  useEffect(() => {
    if (!switcherOpen) return
    const handlePointerDown = (event: MouseEvent) => {
      if (
        switcherRef.current &&
        !switcherRef.current.contains(event.target as Node)
      ) {
        setSwitcherOpen(false)
      }
    }
    document.addEventListener("mousedown", handlePointerDown)
    return () => document.removeEventListener("mousedown", handlePointerDown)
  }, [switcherOpen])

  // Close tab context/action menu on outside click or scroll/resize
  useEffect(() => {
    if (!tabMenu) return
    const handlePointerDown = (event: MouseEvent) => {
      if (
        tabMenuRef.current &&
        !tabMenuRef.current.contains(event.target as Node)
      ) {
        setTabMenu(null)
      }
    }
    const handleScrollOrResize = () => {
      setTabMenu(null)
    }
    document.addEventListener("mousedown", handlePointerDown)
    window.addEventListener("resize", handleScrollOrResize)
    return () => {
      document.removeEventListener("mousedown", handlePointerDown)
      window.removeEventListener("resize", handleScrollOrResize)
    }
  }, [tabMenu])

  // Close pane action menu on outside click or resize
  useEffect(() => {
    if (!paneMenu) return
    const handlePointerDown = (event: MouseEvent) => {
      if (
        paneMenuRef.current &&
        !paneMenuRef.current.contains(event.target as Node)
      ) {
        setPaneMenu(null)
      }
    }
    const handleScrollOrResize = () => {
      setPaneMenu(null)
    }
    document.addEventListener("mousedown", handlePointerDown)
    window.addEventListener("resize", handleScrollOrResize)
    return () => {
      document.removeEventListener("mousedown", handlePointerDown)
      window.removeEventListener("resize", handleScrollOrResize)
    }
  }, [paneMenu])

  useEffect(() => {
    if (tabMenu) {
      window.requestAnimationFrame(() => {
        const firstEnabled = tabMenuRef.current?.querySelector<HTMLButtonElement>(
          '[role="menuitem"]:not(:disabled)',
        )
        ;(firstEnabled ?? tabMenuFirstItemRef.current)?.focus()
      })
    }
  }, [tabMenu])

  useEffect(() => {
    if (paneMenu) {
      window.requestAnimationFrame(() => {
        const firstEnabled = paneMenuRef.current?.querySelector<HTMLButtonElement>(
          '[role="menuitem"]:not(:disabled)',
        )
        ;(firstEnabled ?? paneMenuFirstItemRef.current)?.focus()
      })
    }
  }, [paneMenu])

  // Escape closes active overlay in priority order and restores trigger focus
  useEffect(() => {
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape") return
      if (paneMenu) {
        const trigger = paneMenu.triggerEl
        setPaneMenu(null)
        window.requestAnimationFrame(() => trigger?.focus())
      } else if (tabMenu) {
        const trigger = tabMenu.triggerEl
        setTabMenu(null)
        window.requestAnimationFrame(() => trigger?.focus())
      } else if (splitPicker) {
        const trigger = splitPicker.triggerEl
        setSplitPicker(null)
        window.requestAnimationFrame(() => trigger?.focus())
      } else if (archiveTarget && !archiveBusy) {
        setArchiveTarget(null)
        setArchiveError(null)
        const trigger = modalReturnFocusRef.current
        modalReturnFocusRef.current = null
        window.requestAnimationFrame(() => trigger?.focus())
      } else if (courseForm && !formBusy) {
        setCourseForm(null)
        setFormError(null)
        const trigger = modalReturnFocusRef.current
        modalReturnFocusRef.current = null
        window.requestAnimationFrame(() => trigger?.focus())
      } else if (settingsOpen) {
        setSettingsOpen(false)
        const trigger = settingsReturnFocusRef.current
        settingsReturnFocusRef.current = null
        window.requestAnimationFrame(() => trigger?.focus())
      } else if (switcherOpen) {
        setSwitcherOpen(false)
        window.requestAnimationFrame(() => switcherTriggerRef.current?.focus())
      }
    }
    document.addEventListener("keydown", handleKeyDown)
    return () => document.removeEventListener("keydown", handleKeyDown)
  }, [
    archiveBusy,
    archiveTarget,
    courseForm,
    formBusy,
    paneMenu,
    settingsOpen,
    splitPicker,
    switcherOpen,
    tabMenu,
  ])

  // Focus course title field when opening create/edit modal
  useEffect(() => {
    if (courseForm) {
      window.requestAnimationFrame(() => {
        titleInputRef.current?.focus()
      })
    }
  }, [courseForm])

  // Focus close button when opening settings drawer
  useEffect(() => {
    if (settingsOpen) {
      window.requestAnimationFrame(() => {
        settingsCloseBtnRef.current?.focus()
      })
    }
  }, [settingsOpen])

  const openSettingsDrawer = useCallback(() => {
    if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) {
      settingsReturnFocusRef.current = document.activeElement
    }
    setSettingsQuery("")
    setSectionList(true)
    setSettingsSection("appearance")
    setSettingsOpen(true)
  }, [])

  useEffect(() => {
    if (remote || window !== window.top || !Reflect.get(window, "chrome")?.webview) return
    const show = () => {
      if (!Reflect.get(window, "__examOpenModelSettings")) return
      Reflect.deleteProperty(window, "__examOpenModelSettings")
      openSettingsDrawer()
      setSectionList(false)
      setSettingsSection("providers")
    }
    window.addEventListener("exam-local-settings", show)
    show()
    return () => window.removeEventListener("exam-local-settings", show)
  }, [openSettingsDrawer])

  const closeSettingsDrawer = useCallback(() => {
    setSearchEntry(false)
    setSettingsOpen(false)
    const trigger = settingsReturnFocusRef.current
    settingsReturnFocusRef.current = null
    window.requestAnimationFrame(() => trigger?.focus())
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    if (remote) return
    void fetchStorageSettings(controller.signal).then(settings => {
      if (!controller.signal.aborted && settings.switch_error) setStatusNotice(settings.switch_error)
    }).catch(() => { /* Startup errors remain visible in the storage panel. */ })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    if (!supports("welcome") || loadingNotebooks || loadError || (!remote && (activeNotebooks.length || archivedNotebooks.length))) return
    const controller = new AbortController()
    let revision = 0
    const refresh = () => {
      const request = ++revision
      void getWelcomeInfo(controller.signal).then(info => {
        if (controller.signal.aborted || request !== revision) return
        setFirstLaunch(info.status === "new")
        setWelcomeChat(info.chat_model)
      }).catch(() => { /* Don't block an existing workspace if the status is unavailable. */ })
    }
    refresh()
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, refresh)
    return () => {
      controller.abort()
      window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, refresh)
    }
  }, [loadingNotebooks, loadError, activeNotebooks.length, archivedNotebooks.length])



  const handleCollapseSidePane = useCallback(
    (side: "left" | "right") => {
      const paneEl =
        side === "left" ? sourcesPaneRef.current : studioPaneRef.current
      const hadFocus =
        typeof document !== "undefined" &&
        Boolean(paneEl && paneEl.contains(document.activeElement))
      if (side === "left") {
        updatePrefs({ leftCollapsed: true })
      } else {
        updatePrefs({ rightCollapsed: true })
      }
      if (hadFocus) {
        window.requestAnimationFrame(() => {
          if (side === "left") {
            restoreLeftBtnRef.current?.focus()
          } else {
            restoreRightBtnRef.current?.focus()
          }
        })
      }
    },
    [updatePrefs],
  )

  const handleExpandSidePane = useCallback(
    (side: "left" | "right") => {
      if (side === "left") {
        updatePrefs({ leftCollapsed: false })
      } else {
        updatePrefs({ rightCollapsed: false })
      }
      window.requestAnimationFrame(() => {
        if (side === "left") {
          collapseLeftBtnRef.current?.focus()
        } else {
          collapseRightBtnRef.current?.focus()
        }
      })
    },
    [updatePrefs],
  )

  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived) {
      setCachedSourcesCount(0)
      return
    }
    const nbId = selectedNotebook.id
    const sync = () => {
      const cached = getCachedSources(nbId)
      setCachedSourcesCount(cached?.length ?? 0)
    }
    sync()
    return subscribeSourcesCache(nbId, sync)
  }, [selectedNotebook])

  const handleSelectNotebook = useCallback((notebook: Notebook) => {
    if (selectedIdRef.current !== notebook.id &&
      !confirmLeavingCourse(selectedIdRef.current, "切换课程")) {
      setSwitcherOpen(false)
      return false
    }
    if (selectedIdRef.current !== notebook.id) resetQuickRequests()
    setStudioDropActive(false)
    setTabMenu(null)
    setPaneMenu(null)
    setSplitPicker(null)
    setSelectedNotebookId(notebook.id)
    setSwitcherOpen(false)
    if (notebook.archived) {
      setMobilePane("main")
    }
    return true
  }, [confirmLeavingCourse, resetQuickRequests])

  const clearSourceCitationNav = useCallback(
    (nbId: string, sourceId: string) => {
      setCitationNavByNotebook((prev) => {
        const nbMap = prev[nbId]
        if (!nbMap || !(sourceId in nbMap)) return prev
        const nextNbMap = { ...nbMap }
        delete nextNbMap[sourceId]
        const next = { ...prev }
        if (Object.keys(nextNbMap).length === 0) {
          delete next[nbId]
        } else {
          next[nbId] = nextNbMap
        }
        return next
      })
    },
    [],
  )

  const handleSelectSource = useCallback(
    (sourceId: string | null, options?: { pin?: boolean; page?: number }) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      const nbId = selectedNotebook.id
      setSelectedSourceByNotebook((prev) => ({ ...prev, [nbId]: sourceId }))
      if (sourceId !== null) {
        const cached = findCachedSource(nbId, sourceId)
        if (cached?.kind === "pdf" && options?.page) {
          const target: CitationNavigationTarget = {
            sourceId, sourceVersion: cached.version, filename: cached.filename,
            locator: { kind: "pdf", page: options.page }, navigationId: ++citationNavSeqRef.current,
            excerpt: "", citationId: "forge",
          }
          setCitationNavByNotebook(prev => ({
            ...prev, [nbId]: { ...prev[nbId], [sourceId]: target },
          }))
        } else {
          clearSourceCitationNav(nbId, sourceId)
        }
        applyTabMutation(nbId, (current) => {
          const opened = openSourceTabSafely(
            current,
            {
              id: sourceTabId(sourceId),
              kind: "source",
              notebookId: nbId,
              sourceId,
              sourceKind: cached?.kind,
              title: cached?.filename ?? "资料阅读",
              closable: true,
            },
            { pin: Boolean(options?.pin) },
          )
          const chat = current.tabs.find(t => t.kind === "conversation" && t.id === current.activeTabId)
            ?? current.tabs.find(t => t.kind === "conversation")
          if (!tablet || !chat) return opened
          return setSplitRatio(enterSplitMode(opened, {
            anchorTabId: sourceTabId(sourceId), otherTabId: chat.id,
            direction: "horizontal", activePane: 0,
          }), current.split?.ratio ?? 0.6)
        })
        setMobilePane("main")
      }
    },
    [applyTabMutation, clearSourceCitationNav, selectedNotebook, tablet],
  )

  const handlePinSource = useCallback(
    (sourceId: string) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      const nbId = selectedNotebook.id
      setSelectedSourceByNotebook((prev) => ({ ...prev, [nbId]: sourceId }))
      clearSourceCitationNav(nbId, sourceId)
      const cached = findCachedSource(nbId, sourceId)
      applyTabMutation(nbId, (current) =>
        openSourceTabSafely(
          current,
          {
            id: sourceTabId(sourceId),
            kind: "source",
            notebookId: nbId,
            sourceId,
            sourceKind: cached?.kind,
            title: cached?.filename ?? "资料阅读",
            closable: true,
          },
          { pin: true },
        ),
      )
      setMobilePane("main")
    },
    [applyTabMutation, clearSourceCitationNav, selectedNotebook, tablet],
  )

  const handleSourceDeleted = useCallback(
    (targetNotebookId: string, sourceId: string) => {
      const targetTabId = sourceTabId(sourceId)
      clearSourceCitationNav(targetNotebookId, sourceId)
      setSelectedSourceByNotebook((prev) =>
        prev[targetNotebookId] === sourceId
          ? { ...prev, [targetNotebookId]: null }
          : prev,
      )
      applyTabMutation(
        targetNotebookId,
        (current) => closeTab(current, targetTabId),
        { explicitCloseTabId: targetTabId },
      )
      setSplitPicker((prev) =>
        prev &&
        prev.notebookId === targetNotebookId &&
        (prev.anchorTabId === targetTabId ||
          prev.excludedTabId === targetTabId ||
          prev.otherPaneTabId === targetTabId)
          ? null
          : prev,
      )
    },
    [applyTabMutation, clearSourceCitationNav],
  )

  const [citationSheet,setCitationSheet]=useState<{course:string; snapshot:CitationSnapshot; terms?:readonly string[]; tabId:string}>()
  useEffect(()=>setCitationSheet(undefined),[selectedNotebookId])
  const [returnToThread, setReturnToThread] = useState<{ course: string; source: string; tabId: string; label?: string }>()
  const handleOpenCitation = useCallback(
    (targetNotebookId: string, snapshot: CitationSnapshot, matchTerms?: readonly string[]) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        selectedNotebook.id !== targetNotebookId ||
        selectedIdRef.current !== targetNotebookId
      ) {
        return
      }
      const navigationId = ++citationNavSeqRef.current
      const navTarget: CitationNavigationTarget = {
        sourceId: snapshot.source_id,
        sourceVersion: snapshot.source_version,
        locator: snapshot.locator,
        navigationId,
        filename: snapshot.filename,
        excerpt: snapshot.excerpt,
        citationId: snapshot.citation_id,
        matchTerms,
      }
      setCitationNavByNotebook((prev) => ({
        ...prev,
        [targetNotebookId]: {
          ...(prev[targetNotebookId] ?? {}),
          [snapshot.source_id]: navTarget,
        },
      }))
      setSelectedSourceByNotebook((prev) => ({
        ...prev,
        [targetNotebookId]: snapshot.source_id,
      }))
      const cached = findCachedSource(targetNotebookId, snapshot.source_id)
      const tabInput = {
        id: sourceTabId(snapshot.source_id),
        kind: "source" as const,
        notebookId: targetNotebookId,
        sourceId: snapshot.source_id,
        sourceKind: cached?.kind,
        title: cached?.filename ?? snapshot.filename,
        closable: true as const,
      }
      setExpanded(null)
      applyTabMutation(targetNotebookId, (current) => {
        if (tablet) {
          const chat = current.tabs.find(t=>t.kind==="conversation" && t.id===current.activeTabId)
          if (chat) return setSplitRatio(enterSplitMode(openSourceTabSafely(current,tabInput,{pin:true}), {
            anchorTabId:tabInput.id, otherTabId:chat.id, direction:"horizontal", activePane:0
          }),current.split?.ratio ?? 0.6)
        }
        if (current.split) {
          const [p0, p1] = current.split.paneTabIds
          if (p0 !== tabInput.id && p1 !== tabInput.id) {
            const otherPane: 0 | 1 = current.split.activePane === 0 ? 1 : 0
            const otherTab = current.tabs.find(
              (t) => t.id === current.split!.paneTabIds[otherPane],
            )
            if (
              otherTab &&
              (otherTab.kind === "source" || otherTab.kind === "reader-empty")
            ) {
              const focusedOther = focusSplitPane(current, otherPane)
              return openSourceTabSafely(focusedOther, tabInput, { pin: false })
            }
          }
        }
        return openSourceTabSafely(current, tabInput, { pin: false })
      })
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook, tablet],
  )

  const handleCitationUnavailable = useCallback(
    (targetNotebookId: string, detail: CitationUnavailableDetail) => {
      const key = buildCitationLocatorKey({
        source_id: detail.sourceId,
        source_version: detail.sourceVersion,
        locator: detail.locator,
      })
      setUnavailableCitationsByNotebook((prev) => {
        if (prev[targetNotebookId]?.[key]) return prev
        return {
          ...prev,
          [targetNotebookId]: {
            ...(prev[targetNotebookId] ?? {}),
            [key]: true,
          },
        }
      })
    },
    [],
  )

  const handleConversationUpdated = useCallback((targetNotebookId: string) => {
    setConversationRefreshByNotebook((prev) => ({
      ...prev,
      [targetNotebookId]: (prev[targetNotebookId] ?? 0) + 1,
    }))
  }, [])

  const handleConversationRenamed = useCallback(
    (targetNotebookId: string, updated: Conversation) => {
      setConversationsByNotebook((prev) => ({
        ...prev,
        [targetNotebookId]: {
          ...(prev[targetNotebookId] ?? {}),
          [updated.id]: updated,
        },
      }))
      applyTabMutation(targetNotebookId, (current) =>
        updateTabMeta(current, conversationTabId(updated.id), {
          title: updated.title,
        }),
      )
      setConversationRefreshByNotebook((prev) => ({
        ...prev,
        [targetNotebookId]: (prev[targetNotebookId] ?? 0) + 1,
      }))
    },
    [applyTabMutation],
  )

  const handleNoteSaved = useCallback((targetNotebookId: string) => {
    if (selectedIdRef.current === targetNotebookId) setForgeSummaryNonce(n => n + 1)
    setSourcesRefreshByNotebook((prev) => ({
      ...prev,
      [targetNotebookId]: (prev[targetNotebookId] ?? 0) + 1,
    }))
  }, [])

  const handleOpenNoteInEditor = useCallback(
    (targetNotebookId: string, noteId: string) => {
      resetQuickRequests()
      setEditingCourse(targetNotebookId)
      if(!compactLayout)setLeftRailTab("notes")
      setActiveNoteIdByNotebook((prev) => ({
        ...prev,
        [targetNotebookId]: noteId,
      }))
      setMobilePane("main")
      applyTabMutation(targetNotebookId, (current) =>
        openEphemeralTab(current, {
          id: "notes",
          kind: "notes",
          notebookId: targetNotebookId,
          title: "笔记",
          closable: true,
        }),
      )
    },
    [applyTabMutation,compactLayout,resetQuickRequests],
  )

  const handleOpenStartTab = useCallback(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    setMobilePane("main")
    setForgePreview(undefined)
    applyTabMutation(nbId, (current) => {
      if (current.tabs.length === 0) {
        return current
      }
      return openEphemeralTab(current, {
        id: "start",
        kind: "start",
        notebookId: nbId,
        title: "新标签页",
        closable: true,
      })
    })
  }, [applyTabMutation, selectedNotebook])

  const handleConfirmRenameConversation = useCallback(
    async (event: React.FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      if (!renameConvModal || renameConvBusy) return
      const cleaned = renameConvDraft.trim()
      if (!cleaned) {
        setRenameConvError("会话标题不能为空。")
        return
      }
      setRenameConvBusy(true)
      setRenameConvError(null)
      try {
        const updated = await updateConversation(
          renameConvModal.notebookId,
          renameConvModal.conversationId,
          { title: cleaned },
        )
        handleConversationRenamed(renameConvModal.notebookId, updated)
        setRenameConvModal(null)
      } catch (err) {
        setRenameConvError(formatErrorMessage(err, "重命名会话失败，请重试。"))
      } finally {
        setRenameConvBusy(false)
      }
    },
    [handleConversationRenamed, renameConvBusy, renameConvDraft, renameConvModal],
  )

  const handleQuickOpenReader = useCallback(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    setMobilePane("main")
    applyTabMutation(nbId, (current) => {
      if (current.split) {
        const focusedTab = current.tabs.find(
          (t) => t.id === current.split!.paneTabIds[current.split!.activePane],
        )
        if (focusedTab?.kind === "source" || focusedTab?.kind === "reader-empty") {
          return focusTab(current, focusedTab.id)
        }
      }
      const existingSourceTab = current.tabs.find((t) => t.kind === "source")
      if (existingSourceTab) {
        return focusTab(current, existingSourceTab.id)
      }
      const existingEmpty = current.tabs.find((t) => t.kind === "reader-empty")
      if (existingEmpty) {
        return focusTab(current, existingEmpty.id)
      }
      const fallbackSourceId = selectedSourceByNotebook[nbId] ?? null
      if (fallbackSourceId) {
        const cached = findCachedSource(nbId, fallbackSourceId)
        return openEphemeralTab(current, {
          id: sourceTabId(fallbackSourceId),
          kind: "source",
          notebookId: nbId,
          sourceId: fallbackSourceId,
          sourceKind: cached?.kind,
          title: cached?.filename ?? "资料阅读",
          closable: true,
        })
      }
      return openEphemeralTab(current, {
        id: "reader-empty",
        kind: "reader-empty",
        notebookId: nbId,
        title: "资料阅读",
        closable: true,
      })
    })
  }, [applyTabMutation, selectedNotebook, selectedSourceByNotebook])

  const handleQuickOpenNotes = useCallback(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    // A delayed automatic conversation must not replace an explicitly opened note.
    resetQuickRequests()
    if(!compactLayout){
      setLeftRailTab("notes")
      setFocusMode(false)
      if(prefs.leftCollapsed)handleExpandSidePane("left")
    }
    setMobilePane("main")
    applyTabMutation(nbId, (current) => {
      const left = current.split?.paneTabIds[0] ?? current.activeTabId
      const opened = (tablet ? openRegularTab : openEphemeralTab)(current, {
        id: "notes",
        kind: "notes",
        notebookId: nbId,
        title: "笔记",
        closable: true,
      })
      if (!tablet || !left || !current.tabs.some(t=>t.id===left && (t.kind==="source" || t.kind==="studio"))) return opened
      return setSplitRatio(enterSplitMode(opened,{anchorTabId:left,otherTabId:"notes",direction:"horizontal",activePane:1}), current.split?.ratio ?? .6)
    })
  }, [applyTabMutation, selectedNotebook,tablet,compactLayout,prefs.leftCollapsed,handleExpandSidePane,resetQuickRequests])

  const handleShowConversationDrawer = useCallback(() => {
    sync.refresh()
    setFocusMode(false)
    setLeftRailTab("conversations")
    if (compactLayout) {
      setMobilePane("sources")
    } else if (prefs.leftCollapsed) {
      handleExpandSidePane("left")
    }
  }, [compactLayout, handleExpandSidePane, prefs.leftCollapsed, sync.refresh])

  const handleOpenConversation = useCallback(
    (conversation: Conversation) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        conversation.notebook_id !== selectedNotebook.id
      ) {
        return
      }
      const nbId = selectedNotebook.id
      quickList.current?.abort()
      setOpening(null)
      setConversationsByNotebook((prev) => ({
        ...prev,
        [nbId]: {
          ...(prev[nbId] ?? {}),
          [conversation.id]: conversation,
        },
      }))
      applyTabMutation(nbId, (current) =>
        openEphemeralTab(current, {
          id: conversationTabId(conversation.id),
          kind: "conversation",
          notebookId: nbId,
          conversationId: conversation.id,
          title: conversation.title,
          closable: true,
        }),
      )
      setLeftRailTab("conversations")
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook],
  )

  const handleOpenRegularConversation = useCallback(
    (conversation: Conversation) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        conversation.notebook_id !== selectedNotebook.id
      ) {
        return
      }
      const nbId = selectedNotebook.id
      setConversationsByNotebook((prev) => ({
        ...prev,
        [nbId]: {
          ...(prev[nbId] ?? {}),
          [conversation.id]: conversation,
        },
      }))
      applyTabMutation(nbId, (current) =>
        openRegularTab(current, {
          id: conversationTabId(conversation.id),
          kind: "conversation",
          notebookId: nbId,
          conversationId: conversation.id,
          title: conversation.title,
          closable: true,
        }),
      )
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook],
  )

  const handleSplitOpenConversation = useCallback(
    (conversation: Conversation) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        conversation.notebook_id !== selectedNotebook.id
      ) {
        return
      }
      const nbId = selectedNotebook.id
      const targetId = conversationTabId(conversation.id)
      setConversationsByNotebook((prev) => ({
        ...prev,
        [nbId]: {
          ...(prev[nbId] ?? {}),
          [conversation.id]: conversation,
        },
      }))
      applyTabMutation(nbId, (current) => {
        const withTab = openRegularTab(current, {
          id: targetId,
          kind: "conversation",
          notebookId: nbId,
          conversationId: conversation.id,
          title: conversation.title,
          closable: true,
        })
        if (!splitEnabled) return withTab
        if (withTab.split) {
          if (
            withTab.split.paneTabIds[0] === targetId ||
            withTab.split.paneTabIds[1] === targetId
          ) {
            return focusTab(withTab, targetId)
          }
          return replaceSplitPaneTab(
            withTab,
            withTab.split.activePane === 0 ? 1 : 0,
            targetId,
          )
        }
        const anchorId =
          current.activeTabId && current.activeTabId !== targetId
            ? current.activeTabId
            : current.tabs.find((t) => t.id !== targetId)?.id
        if (!anchorId) return withTab
        return enterSplitMode(withTab, {
          anchorTabId: anchorId,
          otherTabId: targetId,
          direction: "horizontal",
          anchorPane: 0,
          activePane: 1,
        })
      })
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook, splitEnabled],
  )

  const handlePinConversation = useCallback(
    (conversation: Conversation) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        conversation.notebook_id !== selectedNotebook.id
      ) {
        return
      }
      const nbId = selectedNotebook.id
      setConversationsByNotebook((prev) => ({
        ...prev,
        [nbId]: {
          ...(prev[nbId] ?? {}),
          [conversation.id]: conversation,
        },
      }))
      applyTabMutation(nbId, (current) =>
        pinOrOpenPinnedTab(current, {
          id: conversationTabId(conversation.id),
          kind: "conversation",
          notebookId: nbId,
          conversationId: conversation.id,
          title: conversation.title,
          closable: true,
        }),
      )
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook],
  )

  const handleConversationsLoaded = useCallback(
    (notebookId: string, list: Conversation[]) => {
      const map: Record<string, Conversation> = {}
      for (const item of list) {
        if (item.notebook_id === notebookId) {
          map[item.id] = item
        }
      }
      setConversationsByNotebook((prev) => ({
        ...prev,
        [notebookId]: map,
      }))
      setConversationVerifiedByNotebook((prev) => ({
        ...prev,
        [notebookId]: true,
      }))
      applyTabMutation(notebookId, (current) => {
        let next = current
        for (const tab of current.tabs) {
          if (tab.kind !== "conversation") continue
          const found = map[tab.conversationId]
          if (found) {
            if (found.title !== tab.title) next = updateTabMeta(next, tab.id, { title: found.title })
          } else if (!conversationVerifiedByNotebook[notebookId] && !protectedTab.current(tab) &&
              !conversationsByNotebook[notebookId]?.[tab.conversationId]) {
            // Only prune unverified restored tabs. A refresh cannot close a live editor.
            next = closeTab(next, tab.id)
          }
        }
        return next
      })
    },
    [applyTabMutation, conversationVerifiedByNotebook, conversationsByNotebook],
  )

  const handleConversationDeleted = useCallback(
    (notebookId: string, conversationId: string) => {
      setConversationsByNotebook((prev) => {
        const nextMap = { ...(prev[notebookId] ?? {}) }
        delete nextMap[conversationId]
        return { ...prev, [notebookId]: nextMap }
      })
      applyTabMutation(notebookId, (current) =>
        closeTab(current, conversationTabId(conversationId)),
      )
    },
    [applyTabMutation],
  )

  const visibleThreads=useMemo(()=>{
    const ids=new Set<string>(Object.keys(streamingConvIdsByNotebook[selectedNotebook?.id??""]??{}))
    for(const tab of currentNotebookTabs.tabs){
      if(tab.kind==="conversation"&&(tab.pinned||tab.conversationId===activeConversationId||
         currentNotebookTabs.split?.paneTabIds.includes(tab.id)))ids.add(tab.conversationId)
    }
    return ids
  },[selectedNotebook?.id,activeConversationId,currentNotebookTabs,streamingConvIdsByNotebook])
  useEffect(()=>{
    const release=Array.from(visibleThreads,holdConversation)
    return ()=>release.forEach(fn=>fn())
  },[visibleThreads])
  const previousCourse=useRef<string|undefined>(undefined)
  useEffect(()=>{
    if(loadingNotebooks || !selectedNotebook || selectedNotebook.archived)return
    const nb=selectedNotebook.id
    const controller=new AbortController()
    const old=previousCourse.current
    const timer=setTimeout(()=>{
      previousCourse.current=nb
      for(const course of old&&old!==nb?[old,nb]:[nb]){
      void sweepEmpty(course,course===nb?visibleThreads:new Set(),controller.signal).then(ids=>{
        if(controller.signal.aborted||!ids.length)return
        ids.forEach(id=>handleConversationDeleted(course,id))
        setConversationRefreshByNotebook(prev=>({...prev,[course]:(prev[course]??0)+1}))
      }).catch(()=>{/* Best effort, retry on next navigation. */})
      }
    },650)
    return ()=>{clearTimeout(timer);controller.abort()}
  },[loadingNotebooks,selectedNotebook,visibleThreads,handleConversationDeleted])

  const handleConversationMetaChanged = useCallback(
    (notebookId: string, updated: Conversation) => {
      setConversationsByNotebook((prev) => {
        const currentMap = prev[notebookId] ?? {}
        const nextMap: Record<string, Conversation> = {}
        for (const [id, conv] of Object.entries(currentMap)) {
          if (id === updated.id) {
            nextMap[id] = { ...conv, ...updated }
          } else if (updated.is_primary) {
            nextMap[id] = { ...conv, is_primary: false }
          } else {
            nextMap[id] = conv
          }
        }
        if (!nextMap[updated.id]) {
          nextMap[updated.id] = updated
        }
        return { ...prev, [notebookId]: nextMap }
      })
    },
    [],
  )

  const handleConversationStreamingChange = useCallback(
    (notebookId: string, conversationId: string, streaming: boolean) => {
      setStreamingConvIdsByNotebook((prev) => {
        const current = prev[notebookId] ?? {}
        if (streaming && current[conversationId]) return prev
        if (!streaming && !current[conversationId]) return prev
        const nextMap = { ...current }
        if (streaming) nextMap[conversationId] = true
        else delete nextMap[conversationId]
        return { ...prev, [notebookId]: nextMap }
      })
    },
    [],
  )

  const handleBranchFromMessage = useCallback(
    async (payload: {
      notebookId: string
      conversationId: string
      messageId: string
    }) => {
      try {
        const created = await branchConversation(
          payload.notebookId,
          payload.conversationId,
          payload.messageId,
        )
        setConversationsByNotebook((prev) => ({
          ...prev,
          [payload.notebookId]: {
            ...(prev[payload.notebookId] ?? {}),
            [created.id]: created,
          },
        }))
        setConversationRefreshByNotebook((prev) => ({
          ...prev,
          [payload.notebookId]: (prev[payload.notebookId] ?? 0) + 1,
        }))
        applyTabMutation(payload.notebookId, (current) =>
          openRegularTab(current, {
            id: conversationTabId(created.id),
            kind: "conversation",
            notebookId: payload.notebookId,
            conversationId: created.id,
            title: created.title,
            closable: true,
          }),
        )
        setMobilePane("main")
        setStatusNotice(`已创建分支对话「${created.title}」。`)
      } catch (err) {
        const status = (err as { status?: number })?.status
        if (status === 404 || status === 405) {
          setStatusNotice("分支对话持久接口将在 Migration 23（Task 5）启用后可用。")
          return
        }
        setStatusNotice(formatErrorMessage(err, "创建分支对话失败。"))
      }
    },
    [applyTabMutation],
  )

  const currentPane = useRef(mobilePane)
  currentPane.current = mobilePane
  const handleQuickCreateConversation = useCallback(async (fromStartTab = false, automatic = false) => {
    if (!selectedNotebook || selectedNotebook.archived || quickConvAbortRef.current ||
        selectedIdRef.current !== selectedNotebook.id) {
      return
    }
    const targetNbId = selectedNotebook.id
    if (pendingCreates.current.has(targetNbId)) return
    quickList.current?.abort()
    quickList.current = null
    setOpening({course:targetNbId, failed:false})
    const controller = new AbortController()
    quickConvAbortRef.current = controller
    setCreatingQuickConv(true)

    try {
      // A POST may already have committed when navigation cancels its UI.
      // Keep its settlement barrier so a returning course can re-list first.
      const pending = createConversation(targetNbId, {})
      pendingCreates.current.set(targetNbId, pending)
      const created = await pending.finally(() => pendingCreates.current.delete(targetNbId))
      if (
        controller.signal.aborted ||
        selectedIdRef.current !== targetNbId ||
        created.notebook_id !== targetNbId
      ) {
        return
      }
      setConversationsByNotebook((prev) => ({
        ...prev,
        [targetNbId]: {
          ...(prev[targetNbId] ?? {}),
          [created.id]: created,
        },
      }))
      setConversationRefreshByNotebook((prev) => ({
        ...prev,
        [targetNbId]: (prev[targetNbId] ?? 0) + 1,
      }))
      applyTabMutation(targetNbId, (current) => {
        const opened = openEphemeralTab(current, {
          id: conversationTabId(created.id),
          kind: "conversation",
          notebookId: targetNbId,
          conversationId: created.id,
          title: created.title,
          closable: true,
        })
        if (fromStartTab && !opened.split?.paneTabIds.includes("start")) {
          return closeTab(opened, "start")
        }
        return opened
      })
      if (!automatic || currentPane.current==="main") {
        setLeftRailTab("conversations")
        setMobilePane("main")
      }
      return created.id
    } catch (error: unknown) {
      if (controller.signal.aborted) return
      setOpening({course:targetNbId, failed:true})
      setStatusNotice(formatErrorMessage(error, "新建会话失败，请重试。"))
    } finally {
      if (quickConvAbortRef.current === controller) {
        quickConvAbortRef.current = null
        setCreatingQuickConv(false)
        setOpening(prev => prev?.failed ? prev : null)
      }
    }
  }, [applyTabMutation, selectedNotebook])

  const lookupQuickConversation = useCallback(async (nbId:string) => {
    if (quickConvAbortRef.current || selectedIdRef.current !== nbId) return
    quickList.current?.abort()
    const request = new AbortController()
    quickList.current = request
    setOpening({course:nbId, failed:false})
    try {
      const prior = pendingCreates.current.get(nbId)
      if (prior) await prior.catch(() => undefined)
      if (request.signal.aborted) return
      const list = await listConversations(nbId, request.signal)
      if (request.signal.aborted || selectedIdRef.current !== nbId) return
      // A lookup may predate a draft opened in this tab. Do not reconcile
      // (and potentially close) open tabs from this snapshot.
      const own = list.filter(item => item.notebook_id === nbId)
      setOpening(null)
      return {items:own, signal:request.signal}
    } catch {
      if (!request.signal.aborted && selectedIdRef.current === nbId) {
        setOpening({course:nbId, failed:true})
        setStatusNotice("读取对话失败，请重试。")
      }
    }
  }, [])

  const handleQuickOpenConversations = useCallback(async (automatic=false) => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    setMobilePane("main")

    const openConvTab = currentNotebookTabs.tabs.find(
      (t) => t.kind === "conversation" && t.notebookId === nbId,
    )
    if (openConvTab) {
      quickList.current?.abort()
      setOpening(null)
      setExpanded(null)
      applyTabMutation(nbId, (current) => {
        const left=current.split?.paneTabIds[0] ?? current.activeTabId
        if(tablet && left && current.tabs.some(t=>t.id===left && (t.kind==="source" || t.kind==="studio")))
          return setSplitRatio(enterSplitMode(current,{anchorTabId:left,otherTabId:openConvTab.id,
            direction:"horizontal",activePane:1}),current.split?.ratio ?? .6)
        return focusTab(current,openConvTab.id)
      })
      return
    }

    let candidates = Object.values(conversationsByNotebook[nbId] ?? {})
    if (!candidates.length) {
      const result = await lookupQuickConversation(nbId)
      if (!result || result.signal.aborted) return
      candidates = result.items
    }

    if (automatic && currentPane.current!=="main") return
    if (candidates.length > 0) {
      const sorted = [...candidates].sort((a, b) => {
        if (Boolean(a.is_primary) !== Boolean(b.is_primary)) {
          return a.is_primary ? -1 : 1
        }
        return (b.updated_at || "").localeCompare(a.updated_at || "")
      })
      handleOpenConversation(sorted[0])
      return
    }

    await handleQuickCreateConversation(false, automatic)
  }, [
    applyTabMutation,
    lookupQuickConversation,
    conversationsByNotebook,
    tablet,
    currentNotebookTabs.tabs,
    handleOpenConversation,
    handleQuickCreateConversation,
    selectedNotebook,
  ])

  const handleAskTutorInRecentConversation = useCallback(
    async (prompt: string, examSelection?: ForgeTutorAttachment) => {
      if (!selectedNotebook || selectedNotebook.archived || !prompt.trim()) {
        return
      }
      const nbId = selectedNotebook.id
      if (!examSelection) dispatchForgeTutorPrompt(prompt, nbId)

      // 1. Prefer an already-open conversation tab in the current notebook
      const openConvTab = currentNotebookTabs.tabs.find(
        (t) => t.kind === "conversation" && t.notebookId === nbId,
      )
      if (openConvTab && openConvTab.kind === "conversation") {
        applyTabMutation(nbId, (current) =>
          openEphemeralTab(current, {
            id: openConvTab.id,
            kind: "conversation",
            notebookId: nbId,
            conversationId: openConvTab.conversationId,
            title: openConvTab.title,
            closable: true,
          }),
        )
        setMobilePane("main")
        window.requestAnimationFrame(() => dispatchForgeTutorPrompt(prompt, nbId, examSelection, openConvTab.conversationId))
        return
      }

      // 2. Otherwise pick the most recently active conversation in this notebook
      let candidates = Object.values(conversationsByNotebook[nbId] ?? {})
      if (!candidates.length) {
        const result = await lookupQuickConversation(nbId)
        if (!result || result.signal.aborted) return
        candidates = result.items
      }

      if (candidates.length > 0) {
        const sorted = [...candidates].sort((a, b) =>
          (b.updated_at || "").localeCompare(a.updated_at || ""),
        )
        handleOpenConversation(sorted[0])
        window.requestAnimationFrame(() => dispatchForgeTutorPrompt(prompt, nbId, examSelection, sorted[0].id))
        return
      }

      // 3. Fallback: notebook has no conversations yet -> create one
      const conversationId = await handleQuickCreateConversation()
      if (conversationId) window.requestAnimationFrame(() => dispatchForgeTutorPrompt(prompt, nbId, examSelection, conversationId))
    },
    [
      applyTabMutation,
      lookupQuickConversation,
      conversationsByNotebook,
      currentNotebookTabs.tabs,
      handleOpenConversation,
      handleQuickCreateConversation,
      selectedNotebook,
    ],
  )

  const handleOpenStudioItem = useCallback(
    (item: StudioItem, opts?: { preferCreate?: boolean; fromPreview?: boolean }) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        item.notebookId !== selectedNotebook.id
      ) {
        return
      }
      const nbId = selectedNotebook.id
      setForgePreview((preview) => opts?.fromPreview && preview
        ? { ...preview, awayTo: studioTabId(item.id) } : undefined)
      applyTabMutation(nbId, (current) =>
        (fusion==="desktop" && !opts?.preferCreate ? openEphemeralTab : openRegularTab)(current, {
          id: studioTabId(item.id),
          kind: "studio",
          notebookId: nbId,
          studioItemId: item.id,
          studioKind: item.iconKind,
          createRequest: opts?.preferCreate ? Date.now() : undefined,
          title: item.title,
          closable: true,
        }),
      )
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook, fusion],
  )

  const handlePinStudioItem = useCallback(
    (item: StudioItem) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        item.notebookId !== selectedNotebook.id
      ) {
        return
      }
      const nbId = selectedNotebook.id
      applyTabMutation(nbId, (current) =>
        pinOrOpenPinnedTab(current, {
          id: studioTabId(item.id),
          kind: "studio",
          notebookId: nbId,
          studioItemId: item.id,
          studioKind: item.iconKind,
          title: item.title,
          closable: true,
        }),
      )
      setMobilePane("main")
    },
    [applyTabMutation, selectedNotebook],
  )

  const handlePinCenterTab = useCallback(
    (tabId: string) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      const nbId = selectedNotebook.id
      applyTabMutation(nbId, (current) => pinTabById(current, tabId))
    },
    [applyTabMutation, selectedNotebook],
  )

  function closeBatch(mode: Batch) {
    const nbId = selectedNotebook?.id
    if (!nbId || selectedNotebook.archived) return
    const state = tabsByNotebook[nbId]
    if (!state) return
    const anchor = state.activeTabId
    const approved = new Set(batchTargets(state, mode, anchor, protectedTab.current).map(t => t.id))
    if (!approved.size) { setTabList(false); return }
    if (!window.confirm("关闭 " + approved.size + " 个标签？已排除固定标签、草稿、作答和进行中的任务。")) return
    setTabList(false)
    // A modal confirmation can hold up delivery of pending job and editor updates.
    window.requestAnimationFrame(() => {
      if (selectedIdRef.current !== nbId) return
      applyTabMutation(nbId, current => closeApproved(current, mode, anchor, approved, protectedTab.current),
        { explicitCloseTabId: approved.has("notes") ? "notes" : undefined })
    })
  }

  const handleCloseCenterTab = useCallback(
    (tabId: string) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      const nbId = selectedNotebook.id
      if (tabId === "notes" && !confirmLeavingCourse(nbId, "关闭笔记", true)) return
      if (tabId.startsWith("source:")) {
        const sourceId = tabId.slice("source:".length)
        if (dirtySources.current.get(nbId)?.has(sourceId) &&
          !window.confirm("资料有未保存的改动，确定放弃改动并关闭标签？")) return
        clearSourceCitationNav(nbId, sourceId)
      }
      const current = tabsByNotebook[nbId] ?? createEmptyNotebookTabs(nbId)
      const next = closeTab(current, tabId)
      const closingFocus = document.activeElement
      applyTabMutation(nbId, (state) => closeTab(state, tabId), {
        explicitCloseTabId: tabId,
      })
      window.requestAnimationFrame(() => {
        if (selectedIdRef.current !== nbId) return
        // A keyboard user may already have moved into the surviving editor.
        if (document.activeElement !== document.body && document.activeElement !== closingFocus) return
        if (next.activeTabId) {
          tabButtonRefs.current[next.activeTabId]?.focus()
        } else {
          newConvBtnRef.current?.focus()
        }
      })
    },
    [applyTabMutation, clearSourceCitationNav, confirmLeavingCourse, selectedNotebook, tabsByNotebook],
  )

  const openTabMenuAt = useCallback(
    (
      tab: WorkspaceCenterTab,
      index: number,
      totalTabs: number,
      anchorRect: DOMRect,
      triggerEl: HTMLElement | null,
    ) => {
      const vw = typeof window !== "undefined" ? window.innerWidth : 1280
      const vh = typeof window !== "undefined" ? window.innerHeight : 800
      const menuWidth = Math.round(196 * prefs.uiScale)
      const approxItems =
        (tab.pinned ? 0 : 1) + 4 + (TabZoomBoundary ? 3 : 0) + 2
      const menuHeight = Math.round((approxItems * 36 + 16) * prefs.uiScale)
      const left = Math.max(8, Math.min(anchorRect.left, vw - menuWidth - 8))
      const top = Math.max(
        8,
        Math.min(anchorRect.bottom + 4, vh - menuHeight - 8),
      )
      setPaneMenu(null)
      setTabMenu({
        tabId: tab.id,
        tabTitle: tab.title,
        pinned: tab.pinned,
        index,
        totalTabs,
        left,
        top,
        triggerEl,
      })
    },
    [TabZoomBoundary, prefs.uiScale],
  )

  const openPaneMenuAt = useCallback(
    (
      paneIndex: 0 | 1,
      tab: WorkspaceCenterTab,
      anchorRect: DOMRect,
      triggerEl: HTMLElement | null,
    ) => {
      const vw = typeof window !== "undefined" ? window.innerWidth : 1280
      const vh = typeof window !== "undefined" ? window.innerHeight : 800
      const menuWidth = Math.round(196 * prefs.uiScale)
      const menuHeight = Math.round(212 * prefs.uiScale)
      const left = Math.max(
        8,
        Math.min(anchorRect.right - menuWidth, vw - menuWidth - 8),
      )
      const top = Math.max(
        8,
        Math.min(anchorRect.bottom + 4, vh - menuHeight - 8),
      )
      setTabMenu(null)
      setPaneMenu({
        paneIndex,
        tabId: tab.id,
        tabTitle: tab.title,
        left,
        top,
        triggerEl,
      })
    },
    [prefs.uiScale],
  )

  const openEnterSplitPicker = useCallback(
    (
      tab: WorkspaceCenterTab,
      direction: SplitDirection,
      triggerEl: HTMLElement | null,
    ) => {
      if (!splitEnabled || !selectedNotebook || selectedNotebook.archived) return
      setTabMenu(null)
      setPaneMenu(null)
      setSplitPicker({
        notebookId: selectedNotebook.id,
        mode: "enter-split",
        direction,
        anchorTabId: tab.id,
        anchorPane: 0,
        anchorTabTitle: tab.title,
        excludedTabId: tab.id,
        triggerEl,
      })
    },
    [selectedNotebook, splitEnabled],
  )

  const openReplacePanePicker = useCallback(
    (paneIndex: 0 | 1, triggerEl: HTMLElement | null) => {
      if (!splitEnabled || !selectedNotebook || selectedNotebook.archived) return
      const current = tabsByNotebook[selectedNotebook.id]
      if (!current?.split) return
      const targetTabId = current.split.paneTabIds[paneIndex]
      const otherTabId = current.split.paneTabIds[paneIndex === 0 ? 1 : 0]
      setTabMenu(null)
      setPaneMenu(null)
      setSplitPicker({
        notebookId: selectedNotebook.id,
        mode: "replace-pane",
        direction: current.split.direction,
        targetPane: paneIndex,
        excludedTabId: targetTabId,
        otherPaneTabId: otherTabId,
        triggerEl,
      })
    },
    [selectedNotebook, splitEnabled, tabsByNotebook],
  )

  const handleSplitPickerSelect = useCallback(
    (selection: SplitContentSelection) => {
      if (!splitEnabled || !splitPicker) return
      const targetNbId = splitPicker.notebookId
      const pickerSnapshot = splitPicker
      setSplitPicker(null)
      applyTabMutation(targetNbId, (current) => {
        if (pickerSnapshot.mode === "enter-split" && pickerSnapshot.anchorTabId) {
          return commitEnterSplitWithSelection(current, {
            anchorTabId: pickerSnapshot.anchorTabId,
            anchorPane: pickerSnapshot.anchorPane ?? 0,
            direction: pickerSnapshot.direction,
            selection,
          })
        }
        if (
          pickerSnapshot.mode === "replace-pane" &&
          pickerSnapshot.targetPane !== undefined
        ) {
          return commitReplaceSplitPaneWithSelection(current, {
            targetPane: pickerSnapshot.targetPane,
            selection,
          })
        }
        return current
      })
      setMobilePane("main")
    },
    [applyTabMutation, splitEnabled, splitPicker],
  )

  const handleFocusSplitPane = useCallback(
    (paneIndex: 0 | 1) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      applyTabMutation(selectedNotebook.id, (cur) =>
        focusSplitPane(cur, paneIndex),
      )
    },
    [applyTabMutation, selectedNotebook],
  )

  const handleSwapSplitPanes = useCallback(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    applyTabMutation(selectedNotebook.id, (cur) => swapSplitPanes(cur))
  }, [applyTabMutation, selectedNotebook])

  const handleToggleSplitDirection = useCallback(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    applyTabMutation(selectedNotebook.id, (cur) => toggleSplitDirection(cur))
  }, [applyTabMutation, selectedNotebook])

  const handleExitSplitMode = useCallback(() => {
    if (!selectedNotebook || selectedNotebook.archived) return
    const nbId = selectedNotebook.id
    const cur = tabsByNotebook[nbId]
    const next = cur ? exitSplitMode(cur) : cur
    applyTabMutation(nbId, (state) => exitSplitMode(state))
    if (next?.activeTabId) {
      window.requestAnimationFrame(() => {
        tabButtonRefs.current[next.activeTabId!]?.focus()
      })
    }
  }, [applyTabMutation, selectedNotebook, tabsByNotebook])

  const dispatchTabZoomCommand = useCallback(
    (tabId: string, action: WorkspaceTabZoomAction) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      setZoomCommand({
        notebookId: selectedNotebook.id,
        tabId,
        command: { id: ++zoomCmdSeqRef.current, action },
      })
    },
    [selectedNotebook],
  )

  const tabsByNotebookRef = useRef(tabsByNotebook)
  tabsByNotebookRef.current = tabsByNotebook

  const handleTabInteractionDrop = useCallback(
    (drop: WorkspaceTabDrop) => {
      if (!selectedNotebook || selectedNotebook.archived) return
      if (drop.notebookId !== selectedNotebook.id) return
      if (!splitEnabled && drop.kind === "snap") return
      const nbId = selectedNotebook.id
      const current = tabsByNotebookRef.current[nbId] ?? createEmptyNotebookTabs(nbId)
      const resolution = applySplitDropIntent(current, drop)
      if (resolution.type === "applied") {
        applyTabMutation(nbId, (state) => {
          const updated = applySplitDropIntent(state, drop)
          return updated.type === "applied" ? updated.state : state
        })
      } else if (resolution.type === "open-picker") {
        const anchorTab = current.tabs.find((t) => t.id === resolution.anchorTabId)
        setTabMenu(null)
        setPaneMenu(null)
        setSplitPicker({
          notebookId: nbId,
          mode: "enter-split",
          direction: resolution.direction,
          anchorTabId: resolution.anchorTabId,
          anchorPane: resolution.anchorPane,
          anchorTabTitle: anchorTab?.title,
          excludedTabId: resolution.anchorTabId,
          triggerEl: tabButtonRefs.current[resolution.anchorTabId] ?? null,
        })
      }
    },
    [applyTabMutation, selectedNotebook, splitEnabled],
  )

  const handleCenterTabKeyDown = useCallback(
    (
      event: KeyboardEvent<HTMLButtonElement>,
      index: number,
      tab: WorkspaceCenterTab,
    ) => {
      const tabs = currentNotebookTabs.tabs
      if (tabs.length === 0) return
      if (
        ((event.ctrlKey && event.shiftKey) || (event.altKey && event.shiftKey)) &&
        (event.key === "ArrowLeft" || event.key === "ArrowRight")
      ) {
        if (!selectedNotebook) return
        event.preventDefault()
        const moveDir = event.key === "ArrowLeft" ? "left" : "right"
        applyTabMutation(selectedNotebook.id, (cur) =>
          moveTabByDirection(cur, tab.id, moveDir),
        )
        window.requestAnimationFrame(() => {
          tabButtonRefs.current[tab.id]?.focus()
        })
        return
      }
      let nextIndex: number | null = null
      if (event.key === "ArrowRight") {
        nextIndex = (index + 1) % tabs.length
      } else if (event.key === "ArrowLeft") {
        nextIndex = (index - 1 + tabs.length) % tabs.length
      } else if (event.key === "Home") {
        nextIndex = 0
      } else if (event.key === "End") {
        nextIndex = tabs.length - 1
      } else if (event.key === "Delete") {
        event.preventDefault()
        handleCloseCenterTab(tab.id)
        return
      } else if (
        event.key === "ContextMenu" ||
        (event.shiftKey && event.key === "F10")
      ) {
        event.preventDefault()
        const rect = event.currentTarget.getBoundingClientRect()
        openTabMenuAt(tab, index, tabs.length, rect, event.currentTarget)
        return
      }
      if (nextIndex !== null && selectedNotebook) {
        event.preventDefault()
        const target = tabs[nextIndex]
        applyTabMutation(selectedNotebook.id, (cur) => focusTab(cur, target.id))
        window.requestAnimationFrame(() => {
          tabButtonRefs.current[target.id]?.focus()
        })
      }
    },
    [
      applyTabMutation,
      currentNotebookTabs.tabs,
      handleCloseCenterTab,
      openTabMenuAt,
      selectedNotebook,
    ],
  )

  // Center pane Studio drag-and-drop handlers (ephemeral feature rule)
  const handleCenterDragOver = useCallback(
    (event: DragEvent<HTMLElement>) => {
      if (!isActiveCourseSelected) return
      if (!event.dataTransfer.types.includes(STUDIO_DRAG_MIME)) {
        return
      }
      event.preventDefault()
      event.dataTransfer.dropEffect = "copy"
      if (!studioDropActive) {
        setStudioDropActive(true)
      }
    },
    [isActiveCourseSelected, studioDropActive],
  )

  const handleCenterDragLeave = useCallback(
    (event: DragEvent<HTMLElement>) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
        setStudioDropActive(false)
      }
    },
    [],
  )

  const handleCenterDrop = useCallback(
    (event: DragEvent<HTMLElement>) => {
      setStudioDropActive(false)
      if (!isActiveCourseSelected || !selectedNotebook) return
      if (!event.dataTransfer.types.includes(STUDIO_DRAG_MIME)) {
        return
      }
      event.preventDefault()
      const raw = event.dataTransfer.getData(STUDIO_DRAG_MIME)
      const matched = parseStudioDragPayload(
        raw,
        selectedNotebook.id,
        studioItems,
      )
      if (matched) {
        handleOpenStudioItem(matched)
      }
    },
    [
      handleOpenStudioItem,
      isActiveCourseSelected,
      selectedNotebook,
      studioItems,
    ],
  )

  const triggerInstantResizeFlag = useCallback(() => {
    setResizingState("instant")
    if (instantResizeTimerRef.current !== null) {
      window.clearTimeout(instantResizeTimerRef.current)
    }
    instantResizeTimerRef.current = window.setTimeout(() => {
      instantResizeTimerRef.current = null
      setResizingState((cur) => (cur === "instant" ? null : cur))
    }, 100)
  }, [])

  // Dual resizer pointer + keyboard handlers
  const beginResizeDrag = useCallback(
    (side: "left" | "right", event: PointerEvent<HTMLDivElement>) => {
      if (event.pointerType === "mouse" && event.button !== 0) return
      event.preventDefault()
      event.currentTarget.focus()
      try {
        event.currentTarget.setPointerCapture(event.pointerId)
      } catch {
        // Ignore if capture is unsupported in synthetic test environments
      }
      dragSessionRef.current = {
        side,
        startX: event.clientX,
        startRenderedWidth:
          side === "left" ? clampedWidths.leftWidth : clampedWidths.rightWidth,
      }
      setResizingState(side)
    },
    [clampedWidths.leftWidth, clampedWidths.rightWidth],
  )

  const moveResizeDrag = useCallback(
    (side: "left" | "right", event: PointerEvent<HTMLDivElement>) => {
      const session = dragSessionRef.current
      if (!session || session.side !== side) return
      const delta = event.clientX - session.startX
      const rawRendered =
        side === "left"
          ? session.startRenderedWidth + delta
          : session.startRenderedWidth - delta
      const measuredContainer =
        workspaceRef.current && workspaceRef.current.clientWidth > 0
          ? workspaceRef.current.clientWidth
          : containerWidth
      updatePrefs((prev) => {
        const logicalCandidate = rawRendered / prev.uiScale
        const clamped = clampPaneWidths({
          leftWidth: side === "left" ? logicalCandidate : prev.leftWidth,
          rightWidth: side === "right" ? logicalCandidate : prev.rightWidth,
          leftCollapsed: prev.leftCollapsed,
          rightCollapsed: prev.rightCollapsed,
          containerWidth: measuredContainer,
          uiScale: prev.uiScale,
        })
        return {
          ...prev,
          leftWidth:
            side === "left"
              ? Math.round(clamped.leftWidth / prev.uiScale)
              : prev.leftWidth,
          rightWidth:
            side === "right"
              ? Math.round(clamped.rightWidth / prev.uiScale)
              : prev.rightWidth,
        }
      })
    },
    [containerWidth, updatePrefs],
  )

  const endResizeDrag = useCallback(() => {
    dragSessionRef.current = null
    setResizingState((cur) =>
      cur === "left" || cur === "right" ? null : cur,
    )
  }, [])

  const handleResizerKeyDown = useCallback(
    (side: "left" | "right", event: KeyboardEvent<HTMLDivElement>) => {
      const step = event.shiftKey ? RESIZER_LARGE_STEP_PX : RESIZER_STEP_PX
      const isLeft = side === "left"
      let nextLogicalWidth: number | null = null

      if (event.key === "ArrowLeft") {
        nextLogicalWidth =
          (isLeft ? prefs.leftWidth : prefs.rightWidth) + (isLeft ? -step : step)
      } else if (event.key === "ArrowRight") {
        nextLogicalWidth =
          (isLeft ? prefs.leftWidth : prefs.rightWidth) + (isLeft ? step : -step)
      } else if (event.key === "Home") {
        nextLogicalWidth = isLeft ? MIN_LEFT_WIDTH : MIN_RIGHT_WIDTH
      } else if (event.key === "End") {
        nextLogicalWidth = isLeft
          ? Math.round(clampedWidths.maxLeft / prefs.uiScale)
          : Math.round(clampedWidths.maxRight / prefs.uiScale)
      } else if (event.key === "0" || event.key === "Enter") {
        nextLogicalWidth = isLeft ? DEFAULT_LEFT_WIDTH : DEFAULT_RIGHT_WIDTH
      }

      if (nextLogicalWidth === null) return
      event.preventDefault()
      triggerInstantResizeFlag()

      const measuredContainer =
        workspaceRef.current && workspaceRef.current.clientWidth > 0
          ? workspaceRef.current.clientWidth
          : containerWidth

      updatePrefs((prev) => {
        const clamped = clampPaneWidths({
          leftWidth: isLeft ? nextLogicalWidth! : prev.leftWidth,
          rightWidth: !isLeft ? nextLogicalWidth! : prev.rightWidth,
          leftCollapsed: prev.leftCollapsed,
          rightCollapsed: prev.rightCollapsed,
          containerWidth: measuredContainer,
          uiScale: prev.uiScale,
        })
        return {
          ...prev,
          leftWidth: isLeft
            ? Math.round(clamped.leftWidth / prev.uiScale)
            : prev.leftWidth,
          rightWidth: !isLeft
            ? Math.round(clamped.rightWidth / prev.uiScale)
            : prev.rightWidth,
        }
      })
    },
    [
      clampedWidths.maxLeft,
      clampedWidths.maxRight,
      containerWidth,
      prefs.leftWidth,
      prefs.rightWidth,
      prefs.uiScale,
      triggerInstantResizeFlag,
      updatePrefs,
    ],
  )

  const openCreateCourse = useCallback(() => {
    if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) {
      modalReturnFocusRef.current = document.activeElement
    }
    setSwitcherOpen(false)
    setFormTitle("")
    setFormDescription("")
    setFormError(null)
    setCourseForm({ mode: "create" })
  }, [])

  const openEditCourse = useCallback((notebook: Notebook) => {
    if (typeof document !== "undefined" && document.activeElement instanceof HTMLElement) {
      modalReturnFocusRef.current = document.activeElement
    }
    setSwitcherOpen(false)
    setFormTitle(notebook.title)
    setFormDescription(notebook.description)
    setFormError(null)
    setCourseForm({ mode: "edit", notebook })
  }, [])

  const closeCourseModal = useCallback(() => {
    setCourseForm(null)
    setFormError(null)
    const trigger = modalReturnFocusRef.current
    modalReturnFocusRef.current = null
    window.requestAnimationFrame(() => trigger?.focus())
  }, [])

  const closeArchiveModal = useCallback(() => {
    setArchiveTarget(null)
    setArchiveError(null)
    const trigger = modalReturnFocusRef.current
    modalReturnFocusRef.current = null
    window.requestAnimationFrame(() => trigger?.focus())
  }, [])

  const handleSubmitCourse = useCallback(
    async (event: React.FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      if (!courseForm || formBusy) return

      const trimmedTitle = formTitle.trim()
      if (!trimmedTitle) {
        setFormError("请输入课程名称。")
        return
      }
      if (trimmedTitle.length > MAX_TITLE_LENGTH) {
        setFormError(`课程名称不能超过 ${MAX_TITLE_LENGTH} 个字符。`)
        return
      }
      if (formDescription.length > MAX_DESCRIPTION_LENGTH) {
        setFormError(`课程简介不能超过 ${MAX_DESCRIPTION_LENGTH} 个字符。`)
        return
      }

      if (courseForm.mode === "edit" && courseForm.notebook) {
        const patch: { title?: string; description?: string } = {}
        if (trimmedTitle !== courseForm.notebook.title) {
          patch.title = trimmedTitle
        }
        if (formDescription !== courseForm.notebook.description) {
          patch.description = formDescription
        }
        if (Object.keys(patch).length === 0) {
          closeCourseModal()
          return
        }

        setFormBusy(true)
        setFormError(null)
        try {
          const response = await fetch(
            `${API_BASE}/notebooks/${encodeURIComponent(courseForm.notebook.id)}`,
            {
              method: "PATCH",
              headers: {
                "Content-Type": "application/json",
                "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
              },
              body: JSON.stringify(patch),
            },
          )
          if (!response.ok) {
            throw new Error(
              await extractErrorMessage(
                response,
                `更新课程失败（HTTP ${response.status}）`,
              ),
            )
          }
          const updated = (await response.json()) as Notebook
          if (updated.archived) {
            setArchivedNotebooks((prev) =>
              sortNotebooks(
                prev.map((item) => (item.id === updated.id ? updated : item)),
              ),
            )
          } else {
            setActiveNotebooks((prev) =>
              sortNotebooks(
                prev.map((item) => (item.id === updated.id ? updated : item)),
              ),
            )
          }
          closeCourseModal()
          setStatusNotice(`已更新课程「${updated.title}」`)
        } catch (err: unknown) {
          setFormError(
            err instanceof Error && err.message
              ? err.message
              : "更新课程失败，请重试。",
          )
        } finally {
          setFormBusy(false)
        }
        return
      }

      if (!confirmLeavingCourse(selectedIdRef.current, "新建并切换课程")) return
      const payload: { title: string; description?: string } = {
        title: trimmedTitle,
      }
      if (formDescription.length > 0) {
        payload.description = formDescription
      }

      setFormBusy(true)
      setFormError(null)
      try {
        const response = await fetch(`${API_BASE}/notebooks`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
          },
          body: JSON.stringify(payload),
        })
        if (!response.ok) {
          throw new Error(
            await extractErrorMessage(
              response,
              `新建课程失败（HTTP ${response.status}）`,
            ),
          )
        }
        const created = (await response.json()) as Notebook
        setActiveNotebooks((prev) => sortNotebooks([created, ...prev]))
        setSelectedNotebookId(created.id)
        setSwitcherFilter("active")
        closeCourseModal()
        setStatusNotice(`已新建课程「${created.title}」`)
      } catch (err: unknown) {
        setFormError(
          err instanceof Error && err.message
            ? err.message
            : "新建课程失败，请重试。",
        )
      } finally {
        setFormBusy(false)
      }
    },
    [closeCourseModal, confirmLeavingCourse, courseForm, formBusy, formDescription, formTitle],
  )

  const handleConfirmArchive = useCallback(async () => {
    if (!archiveTarget || archiveBusy || !confirmLeavingCourse(archiveTarget.id, "归档课程")) return
    setArchiveBusy(true)
    setArchiveError(null)
    try {
      const response = await fetch(
        `${API_BASE}/notebooks/${encodeURIComponent(archiveTarget.id)}`,
        {
          method: "PATCH",
          headers: {
            "Content-Type": "application/json",
            "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
          },
          body: JSON.stringify({ archived: true }),
        },
      )
      if (!response.ok) {
        throw new Error(
          await extractErrorMessage(
            response,
            `归档课程失败（HTTP ${response.status}）`,
          ),
        )
      }
      const updated = (await response.json()) as Notebook
      const remainingActive = activeNotebooks.filter(
        (item) => item.id !== updated.id,
      )
      setActiveNotebooks(remainingActive)
      setArchivedNotebooks((prev) =>
        sortNotebooks([
          updated,
          ...prev.filter((item) => item.id !== updated.id),
        ]),
      )
      hydratedNotebooksRef.current.delete(updated.id)
      setTabsByNotebook((prev) => {
        if (!(updated.id in prev)) return prev
        const next = { ...prev }
        delete next[updated.id]
        return next
      })
      setNotesRetainedByNotebook((prev) => {
        if (!(updated.id in prev)) return prev
        const next = { ...prev }
        delete next[updated.id]
        return next
      })
      if (selectedNotebookId === updated.id) {
        setTabMenu(null)
        setPaneMenu(null)
        setSplitPicker(null)
        setSelectedNotebookId(remainingActive[0]?.id ?? null)
      }
      closeArchiveModal()
      setStatusNotice(`已归档课程「${updated.title}」`)
    } catch (err: unknown) {
      setArchiveError(
        err instanceof Error && err.message
          ? err.message
          : "归档课程失败，请重试。",
      )
    } finally {
      setArchiveBusy(false)
    }
  }, [
    activeNotebooks,
    archiveBusy,
    archiveTarget,
    closeArchiveModal,
    confirmLeavingCourse,
    selectedNotebookId,
  ])

  const handleRestoreNotebook = useCallback(
    async (notebook: Notebook) => {
      if (restoringId) return
      setRestoringId(notebook.id)
      try {
        const response = await fetch(
          `${API_BASE}/notebooks/${encodeURIComponent(notebook.id)}`,
          {
            method: "PATCH",
            headers: {
              "Content-Type": "application/json",
              "X-ExamNotebook-Action": WORKSPACE_ACTION_HEADER,
            },
            body: JSON.stringify({ archived: false }),
          },
        )
        if (!response.ok) {
          throw new Error(
            await extractErrorMessage(
              response,
              `恢复课程失败（HTTP ${response.status}）`,
            ),
          )
        }
        const updated = (await response.json()) as Notebook
        setArchivedNotebooks((prev) =>
          prev.filter((item) => item.id !== updated.id),
        )
        setActiveNotebooks((prev) =>
          sortNotebooks([
            updated,
            ...prev.filter((item) => item.id !== updated.id),
          ]),
        )
        if (selectedIdRef.current !== updated.id &&
          confirmLeavingCourse(selectedIdRef.current, "切换课程")) {
          setSelectedNotebookId(updated.id)
        }
        setSwitcherFilter("active")
        setSwitcherOpen(false)
        setStatusNotice(`已恢复课程「${updated.title}」`)
      } catch (err: unknown) {
        setStatusNotice(
          err instanceof Error && err.message
            ? err.message
            : "恢复课程失败，请重试。",
        )
      } finally {
        setRestoringId(null)
      }
    },
    [confirmLeavingCourse, restoringId],
  )

  const handleStorageChanged = useCallback((_settings: StorageSettingsData) => {
    setLoadingNotebooks(true)
    hydratedNotebooksRef.current.clear()
    setTabsByNotebook({})
    setNotesRetainedByNotebook({})
    setSelectedSourceByNotebook({})
    setConversationsByNotebook({})
    setConversationVerifiedByNotebook({})
    setNoteVerifiedByNotebook({})
    setConversationRefreshByNotebook({})
    setCitationNavByNotebook({})
    setUnavailableCitationsByNotebook({})
    setTabMenu(null)
    setPaneMenu(null)
    setSplitPicker(null)
    setRefreshNonce((n) => n + 1)
    reloadPreferences(true)
    setStatusNotice("数据目录已切换，课程列表已刷新。")
  }, [reloadPreferences])

  const handleHexInputChange = useCallback(
    (rawValue: string) => {
      setHexDraft(rawValue)
      const normalized = normalizeHexColor(rawValue)
      if (normalized) {
        setHexError(null)
        updatePrefs({
          accentColor: "custom",
          customAccentHex: normalized,
        })
      } else if (rawValue.trim() === "") {
        setHexError("请输入 #RRGGBB 格式颜色代码。")
      } else {
        setHexError(null)
      }
    },
    [updatePrefs],
  )

  const handleHexInputBlur = useCallback(() => {
    const normalized = normalizeHexColor(hexDraft)
    if (normalized) {
      setHexDraft(normalized)
      setHexError(null)
      updatePrefs({
        accentColor: "custom",
        customAccentHex: normalized,
      })
    } else {
      setHexError("请输入合法的 6 位十六进制颜色，例如 #145C52。")
    }
  }, [hexDraft, updatePrefs])

  const deviceAppearanceDefaults = useMemo(
    () => getProfileAppearanceDefaults(deviceProfile),
    [deviceProfile],
  )

  const handleResetAppearance = useCallback(() => {
    setHexDraft(deviceAppearanceDefaults.customAccentHex)
    setHexError(null)
    resetDeviceAppearance()
    setAppearanceActionMsg(`已恢复当前${DEVICE_PROFILE_LABELS[deviceProfile]}默认外观`)
  }, [deviceAppearanceDefaults.customAccentHex, deviceProfile, resetDeviceAppearance])

  const handleCopyDesktopAppearance = useCallback(async () => {
    setCopyingDesktopAppearance(true)
    setAppearanceActionMsg(null)
    try {
      const ok = await copyDesktopAppearance()
      setAppearanceActionMsg(
        ok
          ? `已从电脑端复制外观到当前${DEVICE_PROFILE_LABELS[deviceProfile]}`
          : "暂时无法读取电脑端外观设置，请稍后重试",
      )
    } finally {
      setCopyingDesktopAppearance(false)
    }
  }, [copyDesktopAppearance, deviceProfile])

  const isDefaultAppearance = DEVICE_APPEARANCE_KEYS.every(
    (key) => prefs[key] === deviceAppearanceDefaults[key],
  )

  const visibleSwitcherList =
    switcherFilter === "active" ? activeNotebooks : archivedNotebooks

  const workspaceStyle = useMemo(() => {
    const style: Record<string, string> = {
      "--sn-scale": String(prefs.uiScale),
      ...getReadingWidthCssVars(prefs.readingWidth),
      ...getFontPreferenceCssVars(prefs),
      "--sn-paper": READING_PAPERS[prefs.readingPaper][theme === "dark" ? 2 : 1],
      "--sn-study-size": `${prefs.readingSize}px`,
      "--sn-study-leading": String(prefs.readingSpacing),
    }
    if (customAccentTokens) {
      style["--sn-accent"] = customAccentTokens.accent
      style["--sn-accent-fill"] = customAccentTokens.accentFill
      style["--sn-accent-fill-hover"] = customAccentTokens.accentFillHover
      style["--sn-accent-soft"] = customAccentTokens.accentSoft
      style["--sn-accent-ink"] = customAccentTokens.accentInk
    }
    return style as CSSProperties
  }, [
    customAccentTokens,
    prefs.readingWidth,
    prefs.uiScale,
    prefs.readingPaper,
    prefs.readingSize,
    prefs.readingSpacing,
    prefs.readingZhFont,
    prefs.readingLatinFont,
    prefs.uiZhFont,
    prefs.uiLatinFont,
    theme,
  ])

  const bodyStyle = {
    "--sn-left-col": `${clampedWidths.leftWidth}px`,
    "--sn-right-col": `${clampedWidths.rightWidth}px`,
    "--sn-left-render-col": prefs.leftCollapsed
      ? "0px"
      : `${clampedWidths.leftWidth}px`,
    "--sn-right-render-col": prefs.rightCollapsed
      ? "0px"
      : `${clampedWidths.rightWidth}px`,
  } as CSSProperties

  const handleStartForgeJob = useCallback(
    async (
      kind: ForgeJobKind,
      title: string,
      payload: Record<string, unknown>,
    ): Promise<ForgeJob | undefined> => {
      if (!selectedNotebook || selectedNotebook.archived) return undefined
      const nbId = selectedNotebook.id
      const created = await startForgeJob(nbId, { kind, title, payload })
      const isBookCompile =
        kind === "study_book_compile_all" || kind === "study_book_compile_chapter"
      setForgeJobsByNotebook((prev) => {
        const current = prev[nbId] ?? []
        const filtered = current.filter((j) => {
          if (j.id === created.id) return false
          if (
            isBookCompile &&
            created.target_asset_id &&
            j.target_asset_id === created.target_asset_id &&
            (j.kind === "study_book_compile_all" || j.kind === "study_book_compile_chapter") &&
            (j.state === "completed" || j.state === "failed" || j.state === "cancelled")
          ) {
            return false
          }
          return true
        })
        return {
          ...prev,
          [nbId]: [created, ...filtered],
        }
      })
      if (created.target_asset_id) {
        setForgeToasts((prev) =>
          prev.filter(
            (t) => !(t.state === "failed" && t.target_asset_id === created.target_asset_id),
          ),
        )
      }
      return created
    },
    [selectedNotebook],
  )

  const handleCancelForgeJob = useCallback(
    async (jobId: string) => {
      if (!selectedNotebook) return
      const nbId = selectedNotebook.id
      try {
        const updated = await cancelForgeJob(nbId, jobId)
        if ((updated.kind === "flashcards" || updated.kind === "exam_paper") && updated.result_count && selectedIdRef.current === nbId) {
          setForgeSummaryNonce((n) => n + 1)
        }
        setForgeJobsByNotebook((prev) => ({
          ...prev,
          [nbId]: (prev[nbId] ?? []).map((j) => (j.id === jobId ? updated : j)),
        }))
      } catch {
        // ignore cancel race
      }
    },
    [selectedNotebook],
  )

  const handleDismissForgeJob = useCallback(
    async (jobId: string) => {
      if (!selectedNotebook) return
      const nbId = selectedNotebook.id
      try {
        await dismissForgeJob(nbId, jobId)
      } catch {
        // ignore
      }
      setForgeJobsByNotebook((prev) => ({
        ...prev,
        [nbId]: (prev[nbId] ?? []).filter((j) => j.id !== jobId),
      }))
    },
    [selectedNotebook],
  )

  const handleRetryForgeJob = useCallback(async (jobId: string) => {
    if (!selectedNotebook) return
    const nbId = selectedNotebook.id
    try {
      const job = await retryForgeJob(nbId, jobId)
      setForgeJobsByNotebook((prev) => ({
        ...prev,
        [nbId]: [job, ...(prev[nbId] ?? []).filter((j) => j.id !== jobId && j.id !== job.id)],
      }))
      setForgeToasts((prev) =>
        prev.filter(
          (t) =>
            t.id !== jobId &&
            !(job.target_asset_id && t.state === "failed" && t.target_asset_id === job.target_asset_id),
        ),
      )
    } catch (err) {
      setForgeJobsByNotebook((prev) => ({
        ...prev,
        [nbId]: (prev[nbId] ?? []).map((job) => job.id === jobId ? {
          ...job, state: "failed", error_message: err instanceof Error ? err.message : "重新提交任务失败",
        } : job),
      }))
    }
  }, [selectedNotebook])

  const openForgeResultTarget = useCallback(
    (resultKind: string, resultId: string | null, targetNotebookId?: string, inline = false, title?: string, fromPreview = false) => {
      if (targetNotebookId && targetNotebookId !== selectedNotebook?.id) {
        const nb = activeNotebooks.find((n) => n.id === targetNotebookId && !n.archived)
        if (!nb) return
        if (!handleSelectNotebook(nb)) return
        setPendingCrossCourseForgeOpen({
          notebookId: targetNotebookId,
          resultKind,
          resultId,
        })
        return
      }
      const studioIdMap: Record<string, string> = {
        exam_paper: "exam-paper",
        quiz: "quiz",
        flashcards: "flashcards",
        report: "report",
        mindmap: "mindmap",
        interactive_html: "interactive-html",
        presentation: "slides",
        audio_overview: "audio",
        study_book: "study-book",
      }
      const studioId = studioIdMap[resultKind]
      if (!studioId) return
      setForgeLaunchIntent((prev) => (prev && prev.target === studioId ? null : prev))
      if (studioId === "quiz") setQuizRemediationPrompt("")
      const focus = { mode: "view" as const, id: resultId, nonce: Date.now() }
      const target = studioItems.find((s) => s.id === studioId)
      if (target && selectedNotebook) {
        const notebookId = selectedNotebook.id
        if (resultId) {
          setForgeToasts(prev => prev.filter(job => job.notebook_id !== notebookId || job.result_id !== resultId))
        }
        const id = studioTabId(studioId, resultId ?? undefined)
        if (inline && !currentNotebookTabs.tabs.some((tab) => tab.id === id)) {
          setForgePreview({ notebookId: selectedNotebook.id, studioId, anchor: currentNotebookTabs.activeTabId, focus })
        } else {
          setForgePreview((preview) => fromPreview && preview ? { ...preview, awayTo: id } : undefined)
          applyTabMutation(notebookId, (current) => {
            if (current.tabs.some((tab) => tab.id === id)) return focusTab(current, id)
            return openRegularTab(current, {
              id, kind: "studio", notebookId, studioItemId: studioId, studioKind: target.iconKind,
              studioTargetId: resultId ?? undefined,
              title: title ?? forgeFeedByNotebook[notebookId]?.find((entry) => entry.kind === resultKind && entry.id === resultId)?.title ?? target.title,
              closable: true,
            })
          })
        }
        setMobilePane("main")
      }
    },
    [activeNotebooks, applyTabMutation, currentNotebookTabs.activeTabId, currentNotebookTabs.tabs, forgeFeedByNotebook, handleSelectNotebook, selectedNotebook, studioItems],
  )

  useEffect(() => {
    setForgePreview((preview) => preview?.notebookId === selectedNotebook?.id
      && (preview?.anchor === currentNotebookTabs.activeTabId || preview?.awayTo === currentNotebookTabs.activeTabId)
      ? preview : undefined)
  }, [selectedNotebook?.id, currentNotebookTabs.activeTabId])

  useEffect(() => {
    const notebookId = selectedNotebook?.id
    if (!notebookId) return
    const entries = forgeFeedByNotebook[notebookId] ?? []
    applyTabMutation(notebookId, (current) => {
      let next = current
      for (const tab of current.tabs) {
        if (tab.kind !== "studio" || !tab.studioTargetId) continue
        const title = entries.find((entry) => entry.id === tab.studioTargetId)?.title
        if (title && title !== tab.title) next = updateTabMeta(next, tab.id, { title })
      }
      return next
    })
  }, [selectedNotebook?.id, forgeFeedByNotebook, applyTabMutation])

  useEffect(() => {
    if (
      !pendingCrossCourseForgeOpen ||
      selectedNotebook?.id !== pendingCrossCourseForgeOpen.notebookId
    ) {
      return
    }
    const req = pendingCrossCourseForgeOpen
    setPendingCrossCourseForgeOpen(null)
    openForgeResultTarget(req.resultKind, req.resultId, req.notebookId)
  }, [openForgeResultTarget, pendingCrossCourseForgeOpen, selectedNotebook?.id])

  const renderStudioBody = () => {
    if (slots?.renderStudio) {
      return slots.renderStudio({
        notebookId: isActiveCourseSelected ? selectedNotebook.id : null,
        notebookTitle: selectedNotebook?.title ?? null,
        selectedSourceId,
      })
    }

    if (!supports("forge")) {
      return <p className="sn-empty-inline">远程工作区暂不支持 Forge 生成和 Obsidian 同步。</p>
    }
    const nbId = selectedNotebook?.id ?? null
    return (
      <StudioPanel
        mobile={fusion!=="desktop" && supports("forge") && !!nbId}
        historyOpen={!!nbId && historyCourse===nbId}
        onHistory={()=>setHistoryCourse(historyCourse===nbId?undefined:nbId??undefined)}
        onNew={()=>nbId && setNewForge({course:nbId,ids:[]})}
        notebookId={nbId}
        notebookTitle={selectedNotebook?.title}
        libraryRefreshNonce={forgeSummaryNonce}
        notebookArchived={Boolean(selectedNotebook?.archived)}
        loading={loadingNotebooks}
        progress={directory?.chapters.length ? {
          completed: directory.chapters.filter(c => c.read).length, total: directory.chapters.length, title: homeBook?.title,
        } : undefined}
        favorites={prefs.forgeTools}
        onFavoritesChange={forgeTools.save}
        favoritesStatus={forgeTools.status}
        items={studioItems}
        openItemIds={openStudioItemIds}
        activeItemId={activeStudioItemId}
        activeResultId={forgePreviewVisible ? forgePreview?.focus.id : activeTab?.kind === "studio" ? activeTab.studioTargetId : null}
        forgeFeed={nbId ? (forgeFeedByNotebook[nbId] ?? []) : []}
        forgeFeedTotal={nbId ? forgeSummaryByNotebook[nbId]?.generated_count : undefined}
        forgeJobs={nbId ? (forgeJobsByNotebook[nbId] ?? []) : []}
        onOpenItem={(item,options)=>{
          if (options?.preferCreate && fusion !== "desktop")
            setSeedByTool(prev=>({...prev,[item.id]:{course:item.notebookId,ids:[]}}))
          handleOpenStudioItem(item,options)
        }}
        onPinItem={handlePinStudioItem}
        onOpenFeedItem={(entry) => openForgeResultTarget(entry.kind, entry.id, nbId ?? undefined, !prefs.forgeNewTab, entry.title)}
        onOpenLibrary={prefs.forgeNewTab ? (mode) => {
          const library = studioItems.find((item) => item.kind === "forge-library")
          if (!library) return
          setForgeLibraryOpen({ mode, nonce: Date.now() })
          handleOpenStudioItem(library)
        } : undefined}
        onOpenPublishedSource={handleSelectSource}
        onForgeDataChanged={() => setForgeSummaryNonce((n) => n + 1)}
        onCancelForgeJob={(jobId) => void handleCancelForgeJob(jobId)}
        onDismissForgeJob={(jobId) => void handleDismissForgeJob(jobId)}
        onRetryForgeJob={(jobId) => void handleRetryForgeJob(jobId)}
        onOpenForgeJob={(job) => openForgeResultTarget(job.result_kind ?? job.kind, job.result_id, job.notebook_id)}
        onOpenBatchResult={(resultKind, resultId, title) =>
          openForgeResultTarget(resultKind, resultId, nbId ?? undefined, !prefs.forgeNewTab, title)
        }
        onOpenObsidianSync={fusion==="desktop" && !remote && nbId && !selectedNotebook?.archived ? () => setObsidianSyncOpen(true) : undefined}
      />
    )
  }

  const currentUnavailableCitationKeys = useMemo(() => {
    if (!selectedNotebook) return undefined
    const map = unavailableCitationsByNotebook[selectedNotebook.id]
    if (!map) return undefined
    return new Set(Object.keys(map))
  }, [selectedNotebook, unavailableCitationsByNotebook])

  const renderCourseStartHub = (fromStartTab = false) => {
    if (!selectedNotebook) return null
    const nbId = selectedNotebook.id
    const hubSources = startHubSourcesByNotebook[nbId] ?? getCachedSources(nbId) ?? []
    const hubConversations = Object.values(conversationsByNotebook[nbId] ?? {})
    const hubDifficulty = difficultyByNotebook[nbId] ?? "default"
    const hubForgeSummary = forgeSummaryByNotebook[nbId] ?? null

    return (
      <CourseStartHub
        notebookId={nbId}
        notebookTitle={selectedNotebook.title}
        sources={hubSources}
        conversations={hubConversations}
        key={nbId}
        notes={homeNotes[nbId] ?? []}
        feed={forgeFeedByNotebook[nbId] ?? []}
        chapter={homeBook && directory && lastChapter ? {
          title: lastChapter.title, book: homeBook, index: directory.chapters.indexOf(lastChapter) + 1,
        } : undefined}
        courseArt={prefs.courseArt}
        onToggleArt={() => updatePrefs({courseArt: !prefs.courseArt})}
        onOpenNote={id => handleOpenNoteInEditor(nbId, id)}
        onOpenResult={item => openForgeResultTarget(item.kind, item.id, nbId, !prefs.forgeNewTab, item.title)}
        onOpenLibrary={() => {
          const library = studioItems.find(i => i.kind === "forge-library")
          if (library) { setForgeLibraryOpen({ mode: "all", nonce: Date.now() }); handleOpenStudioItem(library) }
        }}
        difficulty={hubDifficulty}
        forgeSummary={hubForgeSummary}
        creatingQuickConv={creatingQuickConv}
        onCreateConversation={() => void handleQuickCreateConversation(fromStartTab)}
        onOpenConversations={handleShowConversationDrawer}
        onOpenNotes={handleQuickOpenNotes}
        onOpenSource={(sourceId) => handleSelectSource(sourceId, { pin: true })}
        onOpenConversation={(conv) => handleOpenConversation(conv)}
        onOpenDifficultySettings={() => {
          setSectionList(false); setSettingsSection("personalize")
          setSettingsOpen(true)
        }}
        onSourcesUploaded={() => {
          setSourcesRefreshByNotebook((prev) => ({
            ...prev,
            [nbId]: (prev[nbId] ?? 0) + 1,
          }))
        }}
        onOpenForgeModule={(module: ForgeModuleShortcut) => {
          const itemIdMap: Record<ForgeModuleShortcut, string> = {
            exam_paper: "exam-paper",
            quiz: "quiz",
            flashcards: "flashcards",
            mindmap: "mindmap",
            mistakes: "mistakes",
            report: "report",
            analytics: "analytics",
            bookmarks: "bookmarks",
          }
          const matched = studioItems.find((i) => i.id === itemIdMap[module])
          if (matched) {
            handleOpenStudioItem(matched)
          } else if (compactLayout) {
            setMobilePane("studio")
          } else if (prefs.rightCollapsed) {
            updatePrefs({ rightCollapsed: false })
          }
        }}
        onOpenForgeRail={() => {
          setFocusMode(false)
          if (compactLayout) {
            setMobilePane("studio")
          } else if (prefs.rightCollapsed) {
            updatePrefs({ rightCollapsed: false })
          }
        }}
      />
    )
  }

  useEffect(()=>{
    function dispatch(e:globalThis.KeyboardEvent){
      if(e.isComposing||e.keyCode===229||e.repeat||e.defaultPrevented||settingsOpen||courseForm||
         document.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not([data-state="closed"]), :popover-open'))return
      const action=actions.find(a=>(prefs.shortcuts[a]||commands[a][1])===chord(e))
      if(!action||action==="exit"&&!focusMode)return
      if((e.target as HTMLElement)?.closest?.('input,textarea,[contenteditable=true]')&&action!=="exit"&&action!=="help")return
      e.preventDefault()
      switch(action){
        case "search": document.querySelector<HTMLButtonElement>(".sn-course-find")?.click();break
        case "chat": void handleQuickCreateConversation();break
        case "input": {
          const input=Array.from(document.querySelectorAll<HTMLElement>(".sn-journal-composer-input")).find(x=>x.getClientRects().length)
          if(input)input.focus()
          else handleQuickOpenConversations()
          break
        }
        case "help": case "settings": openSettingsDrawer()
          if(action==="help"){setSectionList(false);setSettingsSection("help")}
          break
        case "theme": updatePrefs({themeMode:theme==="dark"?"light":"dark"});break
        case "focus":setFocusMode(v=>!v);break
        case "exit":setFocusMode(false);break
        case "notes":handleQuickOpenNotes();break
        case "book":openTextbook();break
        case "forge":setFocusMode(false);if(compactLayout)setMobilePane("studio");else handleExpandSidePane("right");break
        default:if(action!=="sources"){handleShowConversationDrawer();break}
          setFocusMode(false);setLeftRailTab("sources")
          if(compactLayout)setMobilePane("sources");else handleExpandSidePane("left")
      }
    }
    document.addEventListener("keydown",dispatch)
    return ()=>document.removeEventListener("keydown",dispatch)
  })

  function openTextbook(){
    const book=studioItems.find(item=>item.id==="study-book")
    if(!book||!selectedNotebook)return
    let last:string|null=null
    try{last=bookStorage("localStorage").getItem("exam.lastBook."+selectedNotebook.id)}catch{/* optional */}
    const target=currentNotebookTabs.tabs.find(t=>t.kind==="studio"&&t.studioItemId===book.id&&t.studioTargetId===last)
    if(target&&last)openForgeResultTarget("study_book",last,selectedNotebook.id,false,target.title)
    else handleOpenStudioItem(book,{preferCreate:false})
  }

  const renderCenterTabPanel = (tab: WorkspaceCenterTab, forgeFocus?: NonNullable<typeof forgePreview>["focus"]) => {
    if (!selectedNotebook || tab.notebookId !== selectedNotebook.id) {
      return null
    }
    const nbId = selectedNotebook.id

    if (tab.kind === "start") {
      return renderCourseStartHub(true)
    }

    if (tab.kind === "reader-empty") {
      return (
        <div className="sn-slot-empty">
          <p>请从左侧来源列表选择一份资料开始阅读。</p>
        </div>
      )
    }

    if (tab.kind === "source") {
      return slots?.renderReader ? (
        <ReaderTabHost
          notebookId={nbId}
          sourceId={tab.sourceId}
          sourceTitle={tab.title}
          onAskTutor={(prompt) => {
            void handleAskTutorInRecentConversation(prompt)
          }}
          onForgeDataChanged={() => setForgeSummaryNonce((n) => n + 1)}
        >
          {slots.renderReader({
            notebookId: nbId,
            sourceId: tab.sourceId,
            onDirtyChange: (dirty) => {
              const ids = dirtySources.current.get(nbId) ?? new Set<string>()
              if (!dirty) {
                ids.delete(tab.sourceId)
                if (!ids.size) dirtySources.current.delete(nbId)
                return
              }
              ids.add(tab.sourceId)
              dirtySources.current.set(nbId, ids)
              // A preview may be replaced by any later source, including a citation.
              // Keep edited tabs open without pinning them across sessions.
              applyTabMutation(nbId, (current) => {
                if (!current.tabs.some(item => item.id === tab.id && item.preview)) return current
                return {
                  ...current,
                  tabs: current.tabs.map(item => item.id === tab.id ? { ...item, preview: false } : item),
                }
              })
            },
            citationNavigation: citationNavByNotebook[nbId]?.[tab.sourceId] ?? null,
            onCitationUnavailable: (detail) =>
              handleCitationUnavailable(nbId, detail),
          })}
        </ReaderTabHost>
      ) : (
        <div className="sn-slot-empty">
          <p>资料阅读器将在阅读模块接入后显示。</p>
        </div>
      )
    }

    if (tab.kind === "conversations") {
      return (
        <div className="sn-slot-empty">
          <p>请使用左侧边栏的「对话」面板管理课程会话，或点击下方按钮定位左侧列表。</p>
          <button
            type="button"
            className="sn-btn sn-btn-secondary"
            onClick={handleShowConversationDrawer}
          >
            展开左侧对话列表
          </button>
        </div>
      )
    }

    if (tab.kind === "conversation") {
      const convMeta = conversationsByNotebook[nbId]?.[tab.conversationId]
      return slots?.renderConversationThread ? (
        slots.renderConversationThread({
          notebookId: nbId,
          conversationId: tab.conversationId,
          conversationTitle: convMeta?.title ?? tab.title,
          updatedAt: convMeta?.updated_at,
          onOpenHub: handleShowConversationDrawer,
          navigation: {
            mobile: fusion !== "desktop",
            forge: supports("forge") && fusion !== "desktop" ? ids=>setNewForge({course:nbId,ids:[...ids]}) : undefined,
            referenceHost: !compactLayout && activeTab?.id === tab.id && !forgePreviewVisible ? referenceHost : null,
            openSource: id => {
              applyTabMutation(nbId, current => promoteEphemeralTab(current, tab.id))
              handleSelectSource(id, {pin: true})
            },
            creating: creatingQuickConv,
            create: () => void handleQuickCreateConversation(),
            tabControl: fusion==="tablet" ? "omit" : showChatWorkspace ? "hide" : "show",
            showWorkspace: () => setShowChatWorkspace(shown => !shown),
            manageSearch: remote ? undefined : () => {
              openSettingsDrawer()
              setSearchEntry(true)
              setSectionList(false)
              setSettingsSection("providers")
            },
            manageModels: () => { setSectionList(false); setSettingsSection("providers"); setSettingsOpen(true) },
          },
          onConversationRenamed: (updated) =>
            handleConversationRenamed(nbId, updated),
          onOpenCitation: (snapshot, matchTerms) => {
            applyTabMutation(nbId, current => promoteEphemeralTab(current, tab.id))
            if (fusion==="phone" || fusion==="portrait") {
              setCitationSheet({course:nbId,snapshot,terms:matchTerms,tabId:tab.id})
              return
            }
            setReturnToThread({ course: nbId, source: snapshot.source_id, tabId: tab.id })
            handleOpenCitation(nbId, snapshot, matchTerms)
          },
          onConversationUpdated: () => handleConversationUpdated(nbId),
          onActiveTurnPromoted: () =>
            applyTabMutation(nbId, (current) => promoteEphemeralTab(current, tab.id)),
          onBranchFromMessage: handleBranchFromMessage,
          onConversationStreamingChange: (convId, streaming) =>
            handleConversationStreamingChange(nbId, convId, streaming),
          unavailableCitationKeys: currentUnavailableCitationKeys,
        })
      ) : (
        <div className="sn-slot-empty">
          <p>会话详情视图未接入。</p>
        </div>
      )
    }

    if (tab.kind === "note-readonly") {
      return (
        <SplitReadOnlyNoteView
          notebookId={nbId}
          noteId={tab.noteId}
          initialTitle={tab.title}
          onResolvedTitle={(resolvedTitle) => {
            applyTabMutation(nbId, (current) =>
              updateTabMeta(current, tab.id, { title: resolvedTitle }),
            )
          }}
        />
      )
    }

    if (tab.kind === "studio") {
      const item = studioItems.find((s) => s.id === tab.studioItemId)
      if (!item) {
        return (
          <div className="sn-slot-empty">
            <p>未找到对应的 Forge 内容。</p>
          </div>
        )
      }
      const resolvedFocus = forgeFocus ?? (tab.studioTargetId
        ? { mode: "view" as const, id: tab.studioTargetId, nonce: 0 }
        : tab.createRequest ? { mode: "create" as const, id: null, nonce: tab.createRequest } : null)
      const isViewingArtifactTab = Boolean(resolvedFocus?.id) || resolvedFocus?.mode === "view"
      return (
        <div className="sn-studio-tab-scroll" data-reader-kind={item.id}>
          <ReaderDeck kind={item.id} bar={reading && toolId===item.id && (forgePreviewVisible ? !!forgeFocus : tab.id===activeTab?.id) && (isViewingArtifactTab || item.id==="mistakes" || item.id==="flashcards") ? bar : null}>
          <ReadingActions.Provider value={{
            home: handleOpenStartTab,
            settings: () => { openSettingsDrawer(); setSectionList(false) },
            toggleFocus: compactLayout ? undefined : () => setFocusMode(prev => !prev),
            focused: focusMode,
          }}>
          <PlanHost.Provider value={!rightPaneHidden && !compactLayout && !focusMode && (forgePreviewVisible ? !!forgeFocus : tab.id === activeTab?.id) ? planHost : null}>
          <ForgeSeed.Provider value={isViewingArtifactTab ? undefined : seedByTool[item.id]}>
          <Suspense fallback={<div className={item.id==="mindmap"?"sn-forge-empty map-opening":"sn-forge-empty"} role="status" aria-busy="true">正在打开{item.title}…</div>}>
          <StudioItemView
            item={item}
            notebook={selectedNotebook}
            defaultDifficulty={difficultyByNotebook[selectedNotebook.id] ?? "default"}
            quizDefaults={forgeQuizDefaults}
            quizRemediationPrompt={isViewingArtifactTab ? "" : quizRemediationPrompt}
            launchIntent={
              !isViewingArtifactTab && forgeLaunchIntent?.notebookId === selectedNotebook.id
                ? forgeLaunchIntent
                : null
            }
            onClearLaunchIntent={() => setForgeLaunchIntent(null)}
            onLaunchForgeIntent={(intent) => {
              const next: ForgeLaunchIntent = {
                ...intent,
                nonce: ++forgeLaunchNonceRef.current,
              }
              setForgeLaunchIntent(next)
              const target = studioItems.find((s) => s.id === intent.target)
              if (target) {
                handleOpenStudioItem(target, { preferCreate: intent.actionMode === "create" })
              }
            }}
            forgeRefreshNonce={forgeSummaryNonce}
            chapterJump={chapterJump?.course === nbId && chapterJump.book === resolvedFocus?.id
              ? { id: chapterJump.chapter, consume: () => setChapterJump(undefined) } : undefined}
            focusTarget={resolvedFocus}
            onTargetTitle={(title) => {
              if (tab.studioTargetId && tab.title !== title) applyTabMutation(nbId, (current) => updateTabMeta(current, tab.id, { title }))
            }}
            onOpenCreate={() => handleOpenStudioItem(item, { preferCreate: true })}
            onEditCourse={() => openEditCourse(selectedNotebook)}
            onNotebookUpdated={(updated) => {
              const merged = { ...selectedNotebook, ...updated }
              if (merged.archived) {
                setArchivedNotebooks((prev) =>
                  sortNotebooks(prev.map((nb) => (nb.id === merged.id ? merged : nb))),
                )
              } else {
                setActiveNotebooks((prev) =>
                  sortNotebooks(prev.map((nb) => (nb.id === merged.id ? merged : nb))),
                )
              }
            }}
            onForgeDataChanged={() => setForgeSummaryNonce((n) => n + 1)}
            onStartForgeJob={(kind, title, payload) => workFor(tab).submitting(() => handleStartForgeJob(kind, title, payload))}
            forgeJobs={forgeJobsByNotebook[nbId]}
            libraryOpen={forgeLibraryOpen}
            openItemsInNewTab={prefs.forgeNewTab}
            onOpenArtifact={(entry) => openForgeResultTarget(entry.kind, entry.id, nbId, false, entry.title, Boolean(forgeFocus))}
            sourceVersion={sourcesRefreshByNotebook[nbId]}
            onShowSources={(sourceId) => {
              if (compactLayout && !sourceId) setMobilePane("sources")
              if (!compactLayout && prefs.leftCollapsed) handleExpandSidePane("left")
              if (sourceId) handleSelectSource(sourceId)
            }}
            onShowJobs={() => {
              if (compactLayout) setMobilePane("studio")
              else if (prefs.rightCollapsed) handleExpandSidePane("right")
              window.requestAnimationFrame(() => studioPaneRef.current
                ?.querySelector('[data-testid="forge-progress-zone"]')?.scrollIntoView({ block: "nearest" }))
            }}
            onShowProviders={() => {
              openSettingsDrawer()
              setSectionList(false); setSettingsSection("providers")
            }}
            onAskTutor={(prompt, examSelection) => {
              void handleAskTutorInRecentConversation(prompt, examSelection)
            }}
            onOpenExam={(assetId, title) => openForgeResultTarget("exam_paper", assetId, nbId, false, title, Boolean(forgeFocus))}
            onOpenQuiz={(quizId, title) => openForgeResultTarget("quiz", quizId, nbId, false, title, Boolean(forgeFocus))}
            onOpenSource={(sourceId, page) => {
              setReturnToThread({ course: nbId, source: sourceId, tabId: tab.id,
                label: tab.studioItemId === "study-book" ? "返回教材" : tab.studioItemId === "mistakes" ? "返回错题本" : "返回学习" })
              handleSelectSource(sourceId, { pin: true, page })
            }}
            onOpenConversationById={(conversationId, title) => {
              const existing = conversationsByNotebook[nbId]?.[conversationId]
              if (existing) {
                handleOpenConversation(existing)
                return
              }
              const nowIso = new Date().toISOString()
              handleOpenConversation({
                id: conversationId,
                notebook_id: nbId,
                title: title || "教材伴读记录",
                created_at: nowIso,
                updated_at: nowIso,
                message_count: 1,
                pinned: false,
                is_primary: false,
                parent_conversation_id: null,
                branched_from_message_id: null,
              })
            }}
            onOpenForgeModule={(itemId) => {
              const target = studioItems.find((s) => s.id === itemId)
              if (target) handleOpenStudioItem(target, { fromPreview: Boolean(forgeFocus) })
            }}
            onPracticeWeakPoint={(kp) => {
              setQuizRemediationPrompt(`请围绕本课薄弱知识点「${kp}」集中出题，重点强化辨析与易错点。`)
              const quizTarget = studioItems.find((s) => s.id === "quiz")
              if (quizTarget) handleOpenStudioItem(quizTarget, { preferCreate: true })
            }}
          />
          </Suspense>
          </ForgeSeed.Provider>
          </PlanHost.Provider>
          </ReadingActions.Provider>
          </ReaderDeck>
        </div>
      )
    }

    return null
  }

  const isReaderNavActive =
    activeTab?.kind === "source" || activeTab?.kind === "reader-empty"
  const isNotesNavActive = activeTab?.kind === "notes"
  const isConversationsNavActive =
    activeTab?.kind === "conversations" || activeTab?.kind === "conversation"

  const activeSplit = splitEnabled && (fusion==="desktop" || tablet) ? currentNotebookTabs.split : null
  useEffect(() => setExpanded(null), [selectedNotebook?.id, activeSplit?.paneTabIds[0], activeSplit?.paneTabIds[1]])
  const initialCourse = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (!selectedNotebook || selectedNotebook.archived || loadingNotebooks ||
        initialCourse.current === selectedNotebook.id) return
    initialCourse.current = selectedNotebook.id
    if (fusion !== "desktop" && !currentNotebookTabs.tabs.length)
      void handleQuickOpenConversations(true)
  }, [selectedNotebook, loadingNotebooks, fusion, currentNotebookTabs.tabs.length, handleQuickOpenConversations])
  const pairedCourse=useRef<string | undefined>(undefined)
  useEffect(()=>{
    if (!tablet || !selectedNotebook || selectedNotebook.archived || !activeConversationId ||
        activeSplit || currentNotebookTabs.tabs.length!==1 || mobilePane!=="main") return
    const course=selectedNotebook.id
    const sources=startHubSourcesByNotebook[course]
    if (!sources || pairedCourse.current===course) return
    pairedCourse.current=course
    const source=sources.find(item=>item.id===selectedSourceByNotebook[course]) ??
      sources.find(item=>item.kind==="pdf") ?? sources[0]
    if(source)handleSelectSource(source.id,{pin:true})
  },[tablet,selectedNotebook,activeConversationId,activeSplit,currentNotebookTabs.tabs.length,
    mobilePane,startHubSourcesByNotebook,selectedSourceByNotebook,handleSelectSource])
  const mobileChat = fusion!=="desktop" && compactLayout && !!activeConversationId && !activeSplit && !forgePreviewVisible
  useEffect(() => setShowChatWorkspace(false), [activeConversationId, mobilePane])
  useChatViewport(workspaceRef, (mobileChat || tablet) && mobilePane === "main" && !showChatWorkspace)
  const hasNotesTab = currentNotebookTabs.tabs.some((t) => t.kind === "notes")

  useEffect(()=>{
    if((!hasNotesTab||selectedNotebook?.archived)&&railChoice==="notes")setLeftRailTab("sources")
  },[hasNotesTab,railChoice,selectedNotebook?.archived])
  const leftPaneHidden = compactLayout
    ? mobilePane !== "sources"
    : focusMode || prefs.leftCollapsed
  const mainPaneHidden = compactLayout ? mobilePane !== "main" : false
  const rightPaneHidden = compactLayout
    ? mobilePane !== "studio"
    : focusMode || prefs.rightCollapsed

  const fallbackCenterWidth = Math.max(
    280,
    containerWidth -
      (compactLayout || leftPaneHidden ? 0 : clampedWidths.leftWidth) -
      (compactLayout || rightPaneHidden ? 0 : clampedWidths.rightWidth),
  )
  const fallbackCenterHeight =
    typeof window !== "undefined" && window.innerHeight > 0
      ? Math.max(320, window.innerHeight - Math.round(92 * prefs.uiScale))
      : 760

  const splitLayout = useMemo(() => {
    if (!activeSplit) return null
    return resolveSplitLayout({
      preferredDirection: activeSplit.direction,
      ratio: activeSplit.ratio,
      availableWidth:
        viewportSize.width > 0 ? viewportSize.width : fallbackCenterWidth,
      availableHeight:
        viewportSize.height > 0 ? viewportSize.height : fallbackCenterHeight,
      uiScale: prefs.uiScale,
    })
  }, [
    activeSplit,
    fallbackCenterHeight,
    fallbackCenterWidth,
    prefs.uiScale,
    viewportSize.height,
    viewportSize.width,
  ])

  const isDualSplitVisible =
    Boolean(activeSplit) &&
    splitLayout !== null &&
    splitLayout.mode !== "single-fallback"

  const toolId=forgePreviewVisible?forgePreview?.studioId:activeTab?.kind==="studio"?activeTab.studioItemId:null
  const sourceReading=!forgePreviewVisible && activeTab?.kind==="source"
  const reading=fusion!=="desktop" && mobilePane==="main" && (sourceReading || !!toolId)
  const bar=useReaderBar(reading?[selectedNotebook?.id,activeTab?.id,forgePreview?.focus.id].join("/"):"")
  const hasReturnThread = Boolean(
    reading &&
    !tablet &&
    returnToThread &&
    activeTab?.kind === "source" &&
    selectedNotebook &&
    returnToThread.course === selectedNotebook.id &&
    activeTab.sourceId === returnToThread.source &&
    currentNotebookTabs.tabs.some((t) => t.id === returnToThread.tabId),
  )

  useLayoutEffect(() => {
    const offset =
      reading && !tablet
        ? bar.hidden
          ? "env(safe-area-inset-top, 0px)"
          : hasReturnThread
            ? "calc(92px + env(safe-area-inset-top, 0px))"
            : "calc(44px + env(safe-area-inset-top, 0px))"
        : compactLayout && fusion !== "desktop"
          ? "calc(59px + env(safe-area-inset-top, 0px))"
          : compactLayout
            ? `${Math.round(50 * prefs.uiScale)}px`
            : `${Math.round(62 * prefs.uiScale)}px`
    document.documentElement.style.setProperty("--sn-global-top-offset", offset)
  }, [reading, tablet, bar.hidden, hasReturnThread, compactLayout, fusion, prefs.uiScale])

  useEffect(() => {
    return () => {
      document.documentElement.style.removeProperty("--sn-global-top-offset")
    }
  }, [])
  const noteEditor=fusion==="phone" && activeTab?.kind==="notes" && editingCourse===selectedNotebook?.id
  const studyLayer = settingsOpen ? (sectionList ? "settings" : "details") :
    switcherOpen ? "switcher" : expanded!==null ? "expanded" : sourceTools ? "manage" : reading && bar.tools ? bar.modify?"reader-modify":"reader-tools" : reading && bar.hidden ? "immersive" : noteEditor ? "note-editor" : "page"
  useStudyHistory(fusion!=="desktop",{
    course:selectedNotebook?.id??"", pane:mobilePane,rail:leftRailTab,tab:activeTab?.id,layer:studyLayer
  },target=>{
    if (settingsOpen) {
      if (!sectionList && fusion==="phone") setSectionList(true)
      else closeSettingsDrawer()
      return
    }
    if (switcherOpen) {setSwitcherOpen(false);return}
    if(noteEditor&&target.layer!=="note-editor"){setEditingCourse(null);return}
    if (reading && bar.tools){if(bar.modify)bar.setModify(false);else bar.setTools(false);return}
    if (expanded!==null) {setExpanded(null);return}
    if (sourceTools) {setSourceTools(false);return}
    if(reading && bar.hidden){bar.setHidden(false);return}
    if (forgePreviewVisible) setForgePreview(undefined)
    const tab=currentNotebookTabs.tabs.find(t=>t.id===target.tab)
    if (tab && tab.id!==activeTab?.id && selectedNotebook)
      applyTabMutation(selectedNotebook.id,cur=>focusTab(cur,tab.id))
    setLeftRailTab(target.rail==="conversations"?"conversations":"sources")
    setMobilePane(target.pane==="studio"?"studio":target.pane==="sources"?"sources":"main")
  })
  const splitPositionLabels =
    splitLayout?.mode === "vertical" ||
    (splitLayout?.mode === "single-fallback" && activeSplit?.direction === "vertical")
      ? (["上", "下"] as const)
      : (["左", "右"] as const)

  const pane0Tab = activeSplit
    ? currentNotebookTabs.tabs.find(
        (t) => t.id === activeSplit.paneTabIds[0],
      ) ?? null
    : null
  const pane1Tab = activeSplit
    ? currentNotebookTabs.tabs.find(
        (t) => t.id === activeSplit.paneTabIds[1],
      ) ?? null
    : null

  const [sideOutline,setSideOutline]=useState<HTMLElement[] | null>(null)
  useEffect(()=>setSideOutline(null),[selectedNotebookId,pane0Tab?.id,tablet])
  function showOutline(){
    const left=workspaceRef.current?.querySelector<HTMLElement>('[data-workspace-tab-pane="0"]')
    const entries=left?.querySelectorAll<HTMLElement>("article h1,article h2,article h3,.sn-streamdown-content :is(h1,h2,h3),[data-pdf-page]")
    setSideOutline(Array.from(entries??[]).filter(el=>el.getClientRects().length>0))
  }
  const getTabVisibility = (tabId: string): {
    isVisible: boolean
    paneIndex: 0 | 1 | null
  } => {
    if (!activeSplit) {
      return {
        isVisible: activeTab?.id === tabId,
        paneIndex: null,
      }
    }
    const pIdx: 0 | 1 | null =
      activeSplit.paneTabIds[0] === tabId
        ? 0
        : activeSplit.paneTabIds[1] === tabId
          ? 1
          : null
    if (!isDualSplitVisible) {
      return {
        isVisible: pIdx !== null && pIdx === activeSplit.activePane,
        paneIndex: pIdx,
      }
    }
    return {
      isVisible: pIdx !== null,
      paneIndex: pIdx,
    }
  }

  const notesVisibility = getTabVisibility("notes")
  const isNotesVisible = notesVisibility.isVisible
  const showNotesHost =
    Boolean(selectedNotebook && !selectedNotebook.archived) &&
    (hasNotesTab ||
      Boolean(selectedNotebook && notesRetainedByNotebook[selectedNotebook.id]))

  const orderedNonNotesTabs = useMemo(() => {
    const nonNotes = currentNotebookTabs.tabs.filter((t) => t.kind !== "notes")
    for (const tab of nonNotes) {
      const mountKey = `${tab.notebookId}:${tab.id}`
      if (!panelMountOrderRef.current.has(mountKey)) {
        panelMountSeqRef.current += 1
        panelMountOrderRef.current.set(mountKey, panelMountSeqRef.current)
      }
    }
    return [...nonNotes].sort((a, b) => {
      const orderA =
        panelMountOrderRef.current.get(`${a.notebookId}:${a.id}`) ?? 0
      const orderB =
        panelMountOrderRef.current.get(`${b.notebookId}:${b.id}`) ?? 0
      return orderA - orderB
    })
  }, [currentNotebookTabs.tabs])

  const centerInteractive =
    isActiveCourseSelected &&
    !mainPaneHidden &&
    !settingsOpen &&
    !courseForm &&
    !archiveTarget &&
    !splitPicker &&
    !switcherOpen

  const beginSplitDividerDrag = useCallback(
    (event: PointerEvent<HTMLDivElement>) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        !activeSplit ||
        !splitLayout ||
        splitLayout.mode === "single-fallback"
      ) {
        return
      }
      if (event.pointerType === "mouse" && event.button !== 0) return
      event.preventDefault()
      event.currentTarget.focus()
      try {
        event.currentTarget.setPointerCapture(event.pointerId)
      } catch {
        // Ignore if capture is unsupported in synthetic environments
      }
      const rect = mainViewportRef.current?.getBoundingClientRect()
      const width = rect?.width ?? viewportSize.width ?? fallbackCenterWidth
      const height = rect?.height ?? viewportSize.height ?? fallbackCenterHeight
      const axisSpan =
        splitLayout.mode === "horizontal"
          ? Math.max(1, width - SPLIT_DIVIDER_PX)
          : Math.max(
              1,
              height -
                SPLIT_PANE_HEADER_PX * 2 * prefs.uiScale -
                SPLIT_DIVIDER_PX,
            )
      splitDragSessionRef.current = {
        notebookId: selectedNotebook.id,
        mode: splitLayout.mode,
        startPos: splitLayout.mode === "horizontal" ? event.clientX : event.clientY,
        startRatio: splitLayout.clampedRatio,
        axisSpan,
        minRatio: splitLayout.minRatio,
        maxRatio: splitLayout.maxRatio,
      }
      setSplitResizing(true)
    },
    [
      activeSplit,
      fallbackCenterHeight,
      fallbackCenterWidth,
      prefs.uiScale,
      selectedNotebook,
      splitLayout,
      viewportSize.height,
      viewportSize.width,
    ],
  )

  const moveSplitDividerDrag = useCallback(
    (event: PointerEvent<HTMLDivElement>) => {
      const session = splitDragSessionRef.current
      if (!session) return
      const currentPos =
        session.mode === "horizontal" ? event.clientX : event.clientY
      const delta = currentPos - session.startPos
      const rawRatio = session.startRatio + delta / session.axisSpan
      const nextRatio = tablet ? [0.5,0.6].find(x=>Math.abs(rawRatio-x)<0.012) ?? rawRatio : rawRatio
      applyTabMutation(session.notebookId, (cur) =>
        setSplitRatio(cur, nextRatio, {
          minRatio: session.minRatio,
          maxRatio: session.maxRatio,
        }),
      )
    },
    [applyTabMutation,tablet],
  )

  const endSplitDividerDrag = useCallback(() => {
    splitDragSessionRef.current = null
    setSplitResizing(false)
  }, [])

  const handleSplitDividerKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      if (
        !selectedNotebook ||
        selectedNotebook.archived ||
        !activeSplit ||
        !splitLayout ||
        splitLayout.mode === "single-fallback"
      ) {
        return
      }
      const step = event.shiftKey ? SPLIT_RESIZE_LARGE_STEP : tablet ? 0.01 : SPLIT_RESIZE_STEP
      let nextRatio: number | null = null
      if (splitLayout.mode === "horizontal") {
        if (event.key === "ArrowLeft") nextRatio = splitLayout.clampedRatio - step
        else if (event.key === "ArrowRight")
          nextRatio = splitLayout.clampedRatio + step
      } else {
        if (event.key === "ArrowUp") nextRatio = splitLayout.clampedRatio - step
        else if (event.key === "ArrowDown")
          nextRatio = splitLayout.clampedRatio + step
      }
      if (event.key === "Home") nextRatio = splitLayout.minRatio
      else if (event.key === "End") nextRatio = splitLayout.maxRatio
      else if (event.key === "0" || event.key === "Enter") {
        nextRatio = tablet ? 0.6 : DEFAULT_SPLIT_RATIO
      }

      if (nextRatio === null) return
      event.preventDefault()
      triggerInstantResizeFlag()
      applyTabMutation(selectedNotebook.id, (cur) =>
        setSplitRatio(cur, nextRatio!, {
          minRatio: splitLayout.minRatio,
          maxRatio: splitLayout.maxRatio,
        }),
      )
    },
    [
      activeSplit,
      applyTabMutation,
      selectedNotebook,
      splitLayout,
      tablet,
      triggerInstantResizeFlag,
    ],
  )

  const renderAppearanceSection = () => (
    <div className="sn-settings-section sn-view-fade">
      <div className="sn-appearance-grid">
        <div className="sn-appearance-row">
          <span className="sn-appearance-label">显示模式</span>
          <div className="sn-segmented sn-appearance-options" role="group" aria-label="主题模式">
            {THEME_MODES.map((mode) => {
              const active = prefs.themeMode === mode.id
              return (
                <button
                  key={mode.id}
                  type="button"
                  className={`sn-segmented-btn${active ? " is-active" : ""}`}
                  aria-pressed={active}
                  onClick={() => updatePrefs({ themeMode: mode.id })}
                >
                  {mode.id === "light" ? (
                    <IconSun size={14} />
                  ) : mode.id === "dark" ? <IconMoon size={14} /> : null}
                  <span>{mode.label}</span>
                  <span aria-hidden>{active?"✓":""}</span>
                </button>
              )
            })}
          </div>
        </div>

        <WorkspaceScaleControl
          value={prefs.uiScale}
          onChange={(uiScale) => updatePrefs({ uiScale })}
        />
        <StudyPreferences prefs={prefs} update={updatePrefs} />
        {(fusion==="tablet" || fusion==="portrait") && <fieldset className="device-layout"><legend>本设备平板默认布局</legend>
          <div className="sn-segmented">{[["auto","自动"],["dual","优先双栏"],["single","单内容全屏"]].map(([id,label])=>
            <button type="button" key={id} aria-pressed={tabletMode===id} onClick={()=>{
              setTabletMode(id);setExpanded(null);pairedCourse.current=undefined
              try{bookStorage("localStorage").setItem("fusion-tablet-layout",id)}catch{/* session only */}
            }}><span>{label}</span><span aria-hidden>{tabletMode===id?"✓":""}</span></button>)}</div></fieldset>}

        <div className="sn-appearance-row sn-appearance-row-stack">
          <div className="sn-appearance-row-head">
            <span className="sn-appearance-label">内容阅读宽度</span>
            <span className="sn-appearance-hint">
              {READING_WIDTH_OPTIONS.find((opt) => opt.id === prefs.readingWidth)?.hint}
            </span>
          </div>
          <div className="sn-segmented sn-appearance-options" role="group" aria-label="内容阅读宽度" data-testid="reading-width-control">
            {READING_WIDTH_OPTIONS.map((opt) => {
              const active = prefs.readingWidth === opt.id
              return (
                <button
                  key={opt.id}
                  type="button"
                  className={`sn-segmented-btn${active ? " is-active" : ""}`}
                  aria-pressed={active}
                  data-testid={`reading-width-${opt.id}`}
                  onClick={() => updatePrefs({ readingWidth: opt.id })}
                >
                  <span>{opt.label}</span>
                  <span aria-hidden>{active?"✓":""}</span>
                </button>
              )
            })}
          </div>
          <p className="sn-appearance-subhint">
            适用于对话、资料、笔记与研习台文档；PPT 放映、思维导图、学情路径、学习分析与双栏分屏始终自适应铺满可用宽度。
          </p>
        </div>

        <label className="sn-appearance-row" style={{ cursor: "pointer" }}>
          <span className="sn-appearance-label">已生成内容用新标签页打开</span>
          <SettingSwitch
            testId="appearance-forge-new-tab"
            checked={prefs.forgeNewTab}
            onChange={(event) => {
              setForgePreview(undefined)
              updatePrefs({ forgeNewTab: event.target.checked })
            }}
          />
        </label>

        <div className="sn-appearance-row sn-appearance-row-stack">
          <div className="sn-appearance-row-head">
            <span className="sn-appearance-label">强调色</span>
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-xs"
              disabled={isDefaultAppearance}
              onClick={handleResetAppearance}
            >
              恢复默认
            </button>
          </div>

          <div className="sn-accent-group" role="group" aria-label="强调色">
            {ACCENT_OPTIONS.map((opt) => {
              const active = prefs.accentColor === opt.id
              return (
                <button
                  key={opt.id}
                  type="button"
                  className={`sn-accent-btn${active ? " is-active" : ""}`}
                  aria-pressed={active}
                  onClick={() => updatePrefs({ accentColor: opt.id })}
                >
                  <span
                    className="sn-accent-swatch"
                    style={{ backgroundColor: opt.swatch }}
                    aria-hidden="true"
                  />
                  <span>{opt.label}</span>
                </button>
              )
            })}
          </div>

          <div className="sn-custom-accent-box">
            <div style={{ display: "flex", alignItems: "center", gap: 14, flexWrap: "wrap" }}>
              <HueOrbitPicker
                valueHex={prefs.customAccentHex}
                onChangeHex={(next) => {
                  setHexError(null)
                  setHexDraft(next)
                  updatePrefs({
                    accentColor: "custom",
                    customAccentHex: next,
                  })
                }}
              />
              <div style={{ flex: "1 1 160px", display: "flex", flexDirection: "column", gap: 8 }}>
                <div className="sn-palette-swatches" role="group" aria-label="常用色板">
                  {CUSTOM_ACCENT_SWATCHES.map((swatch) => {
                    const active =
                      prefs.accentColor === "custom" &&
                      prefs.customAccentHex.toLowerCase() === swatch.hex
                    return (
                      <button
                        key={swatch.hex}
                        type="button"
                        className={`sn-palette-dot${active ? " is-active" : ""}`}
                        aria-label={`${swatch.label} ${swatch.hex}`}
                        title={`${swatch.label} ${swatch.hex}`}
                        aria-pressed={active}
                        style={{ backgroundColor: swatch.hex }}
                        onClick={() => {
                          setHexError(null)
                          setHexDraft(swatch.hex)
                          updatePrefs({
                            accentColor: "custom",
                            customAccentHex: swatch.hex,
                          })
                        }}
                      />
                    )
                  })}
                </div>
              </div>
            </div>

            <div className="sn-custom-picker-row">
              <label htmlFor={colorPickerId} className="sn-color-picker-label">
                <input
                  id={colorPickerId}
                  type="color"
                  className="sn-color-native"
                  aria-label="选择自定义颜色"
                  value={prefs.customAccentHex}
                  onChange={(e) => {
                    const next = normalizeHexColor(e.target.value)
                    if (next) {
                      setHexError(null)
                      setHexDraft(next)
                      updatePrefs({
                        accentColor: "custom",
                        customAccentHex: next,
                      })
                    }
                  }}
                />
                <span>自定义</span>
              </label>

              <div className="sn-hex-input-wrap">
                <label htmlFor={hexInputId} className="sn-sr-only">
                  自定义颜色代码 #RRGGBB
                </label>
                <input
                  id={hexInputId}
                  type="text"
                  className="sn-input sn-hex-input sn-code-font"
                  aria-label="自定义颜色代码"
                  aria-invalid={hexError ? "true" : undefined}
                  aria-describedby={hexError ? hexErrorId : undefined}
                  maxLength={7}
                  spellCheck={false}
                  autoComplete="off"
                  placeholder="#2643e6"
                  value={hexDraft}
                  onChange={(e) => handleHexInputChange(e.target.value)}
                  onBlur={handleHexInputBlur}
                />
              </div>

              <div
                className="sn-accent-preview-pair"
                aria-label="当前强调色可读性预览"
                data-testid="accent-contrast-preview"
              >
                <span className="sn-accent-preview-btn">按钮</span>
                <span className="sn-accent-preview-text">文本</span>
              </div>
            </div>

            {hexError && (
              <p id={hexErrorId} className="sn-form-error" role="alert">
                {hexError}
              </p>
            )}
          </div>
        </div>

        <div
          className="sn-appearance-row sn-appearance-row-stack sn-appearance-device-scope"
          data-testid="appearance-device-scope"
          data-device-profile={deviceProfile}
        >
          <div className="sn-appearance-row-head">
            <span className="sn-appearance-label">
              当前设备作用域 · {DEVICE_PROFILE_LABELS[deviceProfile]}
            </span>
          </div>
          <p className="sn-appearance-subhint" data-testid="appearance-device-scope-hint">
            外观与阅读仅对当前{DEVICE_PROFILE_LABELS[deviceProfile]}生效，学习与模型偏好跨端同步。
          </p>
          <div className="sn-appearance-device-actions">
            {deviceProfile !== "desktop" && (
              <button
                type="button"
                className="sn-btn sn-btn-ghost sn-btn-sm"
                disabled={copyingDesktopAppearance}
                data-testid="copy-desktop-appearance-btn"
                onClick={() => void handleCopyDesktopAppearance()}
              >
                {copyingDesktopAppearance ? "正在复制…" : "从电脑端复制外观"}
              </button>
            )}
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              disabled={isDefaultAppearance}
              data-testid="reset-device-appearance-btn"
              onClick={handleResetAppearance}
            >
              恢复此设备默认
            </button>
          </div>
          {appearanceActionMsg && (
            <p className="sn-appearance-action-msg" role="status" data-testid="appearance-action-msg">
              {appearanceActionMsg}
            </p>
          )}
        </div>

      </div>
    </div>
  )

  const confirmStorageChange = () => confirmLeavingCourse(selectedIdRef.current, "迁移数据目录")
  const renderStorageSection = () => (
    <div className="sn-settings-section sn-view-fade">
      {slots?.renderSettings ? (
        slots.renderSettings({ onChanged: handleStorageChanged, confirmDraftDiscard: confirmStorageChange })
      ) : (
        <StorageSettings onChanged={handleStorageChanged} confirmDraftDiscard={confirmStorageChange}
          useExisting={guideStep !== null && guideTarget === "storage"}
          hasEdits={() => !!dirtyNotesNotebook.current || dirtySources.current.size > 0}/>
      )}
    </div>
  )

  const learningSettings = (initialCourse = false) => (
        <LearningPersonalizationPanel
          key={selectedNotebook?.id} initialCourse={initialCourse}
          activeNotebookId={selectedNotebook && !selectedNotebook.archived ? selectedNotebook.id : null}
          activeNotebookTitle={selectedNotebook && !selectedNotebook.archived ? selectedNotebook.title : null}
          onQuizDefaultsSaved={(defaults) => {
            quizDefaultsRevision.current += 1
            setForgeQuizDefaults(defaults)
          }}
        />
  )
  const settingsSections: {
    id: SettingsSectionId; label: string; name?: string; group: string; icon: typeof Palette
    keywords: string; render: () => ReactNode
  }[] = [
    { id: "appearance", label: "外观与阅读", name:"外观", group:"常用", icon:Palette, keywords:"主题 纸色 缩放 字体 颜色 强调色 阅读宽度 标签页", render:renderAppearanceSection },
    { id: "connection", label:"工作区与账号", group:"常用", icon:Database, keywords:"本机 远程 登录 退出 网关 改密", render:() => <><ConnectionSettings/>{selectedNotebook&&!selectedNotebook.archived&&supports("learning")&&<SharingControl key={selectedNotebook.id} id={selectedNotebook.id}/>}</> },
    { id: "personalize", label: "学习偏好", name:"个性化", group:"常用", icon:GraduationCap, keywords:"个性化 记忆 上下文 题量 教学 练习 难度 生成", render:() => learningSettings() },
    { id: "shortcuts", label:"快捷键", group:"常用", icon:Keyboard, keywords:"键盘 搜索 操作", render:()=> <Shortcuts saved={prefs.shortcuts} save={shortcuts=>updatePrefs({shortcuts})}/> },
    { id: "providers", label:"模型与厂商", group:"AI 与资料", icon:Cpu, keywords:"API Key 密钥 订阅 Codex 本地 模型目录 联网 搜索 视觉 语音 图像 向量槽 推理 连接", render:() => <ProvidersSettingsPanel key={guideStep !== null ? guideTarget : "settings"} guided={guideStep !== null}
      initialTab={guideStep !== null && (guideTarget === "agents" || guideTarget === "slots" || guideTarget === "search") ? guideTarget : isPersonalCloud() ? "slots" : searchEntry && !remote ? "search" : "api"}/> },
    { id: "parsers", label:"解析与检索", group:"AI 与资料", icon:ScanText, keywords:"OCR PDF MinerU Docling MarkItDown PageIndex 向量 BGE 索引 扫描", render:() => <ParserRetrievalSettingsPanel/> },
    { id: "skills", label:"技能库", group:"AI 与资料", icon:Blocks, keywords:"学科 Skill", render:() => <SkillsSettingsPanel/> },
    { id: "code", label:"代码与排版", group:"个性化", icon:Code2, keywords:"高亮 配色 Python SQL 主题 行内 语言", render:() => <CodePaletteSettingsCard/> },
    { id: "course", label:"课程规则", group:"个性化", icon:School, keywords:"当前课程 覆盖 指令 专属", render:() => isActiveCourseSelected ? learningSettings(true) : <p>请选择未归档的课程后设置专属规则。</p> },
    { id: "storage", label:"存储与数据", name:"存储", group:"数据与集成", icon:Database, keywords:"迁移 备份 数据目录 文件 打开已有工作区 复制 副本", render:renderStorageSection },
    { id: "obsidian", label:"Obsidian", group:"数据与集成", icon:BookMarked, keywords:"同步 笔记库 Vault 导出", render:() => <ObsidianSettingsPanel/> },
    { id: "help", label:"帮助与版本", group:"支持", icon:CircleHelp, keywords:"指南 欢迎 入门 故障", render:() => <QuickStart onConnect={() => { setSettingsQuery(""); selectSection("connection") }} onStart={() => { setGuideStep(0); closeSettingsDrawer() }}/> },
  ]
  const personalCloud = isPersonalCloud()
  const hiddenInMode = (id: SettingsSectionId) => {
    if (personalCloud) return ["storage", "obsidian"].includes(id)
    if (remote) return ["obsidian", "storage", "parsers"].includes(id) || (id === "skills" && !supports("skills"))
    return false
  }
  const availableSections = settingsSections.filter(section =>
    !hiddenInMode(section.id) &&
    (fusion === "desktop" || personalCloud || !["storage", "obsidian", "parsers"].includes(section.id)))
  const filteredSections = availableSections.filter(s =>
    [s.label, s.group, s.keywords].join(" ").toLowerCase().includes(settingsQuery.trim().toLowerCase()))
  const selectSection = (id: SettingsSectionId) => {
    setSettingsSection(id)
    setSectionList(false)
  }

  const activeSettingsSection =
    availableSections.find((s) => s.id === settingsSection) ??
    settingsSections[0]

  const handleSettingsTabKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    idx: number,
  ) => {
    let nextIdx: number | null = null
    if (event.key === "ArrowRight" || event.key === "ArrowDown") {
      nextIdx = (idx + 1) % filteredSections.length
    } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
      nextIdx = (idx - 1 + filteredSections.length) % filteredSections.length
    } else if (event.key === "Home") {
      nextIdx = 0
    } else if (event.key === "End") {
      nextIdx = filteredSections.length - 1
    }
    if (nextIdx !== null) {
      event.preventDefault()
      setSettingsSection(filteredSections[nextIdx].id)
      const el = document.getElementById(
        `${settingsIdPrefix}-tab-${filteredSections[nextIdx].id}`,
      )
      el?.focus({ preventScroll: true })
      el?.scrollIntoView({ block: "nearest" })
    }
  }

  const { hudPercent: uiScaleHudPercent, hudVisible: uiScaleHudVisible } =
    useGlobalUiZoom({
      uiScale: prefs.uiScale,
      onScaleChange: (uiScale) => updatePrefs({ uiScale }),
    })

  return (
    <ConversationSync.Provider value={sync}>
    <GradingContext.Provider value={{ instant: prefs.instantGrade, setInstant: instantGrade => updatePrefs({ instantGrade }) }}>
    <WorkspaceScaleProvider value={prefs.uiScale}>
      <TouchWorkspace.Provider value={fusion !== "desktop"}>
      <PdfFlowPrefContext.Provider value={pdfFlowPrefValue}>
      <CodePaletteProvider
        activeNotebookId={selectedNotebook && !selectedNotebook.archived ? selectedNotebook.id : null}
        activeNotebookTitle={selectedNotebook && !selectedNotebook.archived ? selectedNotebook.title : null}
        isDarkTheme={theme === "dark"}
      >
      <div
        ref={workspaceRef}
        className="sn-workspace"
        onClickCapture={event=>{
          if(fusion==="desktop" || !(event.target instanceof Element))return
          if (event.target.closest("[data-allow-without-source]")) return
          const footer=event.target.closest(".sn-plan-submit button")?.closest(".sn-plan-submit")
          if (!footer?.querySelector("[data-needs-source]"))return
          const form=footer.closest(".sn-plan-form")
          const edit=form?.querySelector<HTMLButtonElement>("[data-edit-sources]")
          event.preventDefault()
          event.stopPropagation()
          if(edit){
            if(edit.getAttribute("aria-expanded")==="false")edit.click()
            edit.focus()
            edit.scrollIntoView({block:"center"})
          }
          else form?.querySelector(".sn-plan-empty")?.scrollIntoView({block:"center"})
        }}
        style={tablet && splitLayout?.mode==="horizontal" ? {...workspaceStyle,
          "--fusion-ratio":splitLayout.clampedRatio} as CSSProperties : workspaceStyle}
        data-theme={theme}
        data-focus={focusMode && !compactLayout || undefined}
        data-accent={prefs.accentColor}
        data-scale={String(prefs.uiScale)}
        data-reading-width={prefs.readingWidth}
        data-reading-pane={reading?(sourceReading?"source":toolId):undefined}
        data-reader-tools={sourceReading && reading && bar.tools ? bar.modify?"modify":"actions" : undefined}
        data-immersive={reading && !tablet && bar.hidden || undefined}
        data-fusion={fusion}
        data-source-tools={sourceTools || undefined}
        data-rail-tab={leftRailTab}
        data-study-layer={studyLayer}
        data-active-study={activeTab?.id}
        data-show-pages={showChatWorkspace || undefined}

        data-layout={compactLayout ? "compact" : "desktop"}
        data-left-collapsed={prefs.leftCollapsed ? "true" : "false"}
        data-right-collapsed={prefs.rightCollapsed ? "true" : "false"}
        data-mobile-pane={mobilePane}
        data-mobile-chat={mobileChat && mobilePane === "main" && !showChatWorkspace || undefined}
        data-resizing={
          resizingState ??
          (splitResizing
            ? splitLayout?.mode === "vertical"
              ? "split-vertical"
              : "split-horizontal"
            : undefined)
        }
      >
        <header className="sn-topbar" inert={reading && !tablet && bar.hidden || undefined} aria-hidden={reading && !tablet && bar.hidden || undefined}>
          {reading && <ReaderBar bar={bar} kind={toolId} filter={toolId==="mistakes"} immersiveAvailable={!tablet}
            title={sourceReading?activeTab.title:studioItems.find(item=>item.id===toolId)?.title??"阅读"}
            back={()=>{
              setForgePreview(undefined)
              if(sourceReading)setLeftRailTab("sources")
              setMobilePane(sourceReading?"sources":"studio")
            }}/>}
          <div className="sn-topbar-left">
            {tablet && isDualSplitVisible && mobilePane==="main" && <button className="sn-icon-btn fusion-folder" aria-label="打开来源" onClick={()=>{setLeftRailTab("sources");setMobilePane("sources")}}><IconFolder size={19}/></button>}
            <a
              href="/"
              className="sn-brand"
              aria-label="ExamNotebook 工作台"
              onClick={(e) => {
                if (window.location.pathname === "/") {
                  e.preventDefault()
                  handleOpenStartTab()
                }
              }}
            >
              <span className="sn-brand-mark" aria-hidden="true" />
              <span className="sn-brand-name">ExamNotebook</span>
            </a>

            <span className="sn-topbar-sep" aria-hidden="true" />

            <div className="sn-switcher-wrap" ref={switcherRef}>
              <button
                ref={switcherTriggerRef}
                type="button"
                className="sn-switcher-trigger"
                aria-haspopup="dialog"
                aria-expanded={switcherOpen}
                title={selectedNotebook?.title}
                aria-label="切换课程"
                onClick={() => setSwitcherOpen((open) => !open)}
              >
                <span className="sn-switcher-label">
                  {loadingNotebooks
                    ? "加载课程…"
                    : selectedNotebook
                      ? selectedNotebook.title
                      : "选择课程"}
                </span>
                {selectedNotebook?.archived && (
                  <span className="sn-tag-archived">已归档</span>
                )}
                <IconChevronDown size={14} />
              </button>

              <div
                className="sn-switcher-menu"
                data-state={switcherOpen ? "open" : "closed"}
                role="dialog"
                aria-label="课程列表"
                aria-hidden={!switcherOpen || undefined}
                inert={!switcherOpen || undefined}
              >
                {switcherOpen && selectedNotebook && !selectedNotebook.archived &&
                  <div className="sn-offline-actions" key={selectedNotebook.id}>
                    <CourseCache course={selectedNotebook.id} title={selectedNotebook.title}/>
                  </div>}
                {switcherOpen && fusion!=="desktop" && selectedNotebook && <details className="fusion-open-tabs">
                  <summary>课程搜索与已打开页面（{currentNotebookTabs.tabs.length}）</summary>
                  <button onClick={()=>{setSwitcherOpen(false);document.querySelector<HTMLButtonElement>(".sn-course-find")?.click()}}>搜索课程内容</button>
                  {currentNotebookTabs.tabs.map(tab=><div key={tab.id}>
                    <button onClick={()=>{
                      setSwitcherOpen(false)
                      setForgePreview(undefined)
                      setMobilePane("main")
                      applyTabMutation(selectedNotebook.id,cur=>focusTab(cur,tab.id))
                    }}>{tab.title}</button>
                    {tab.closable && <button aria-label={"关闭页面 "+tab.title} onClick={()=>handleCloseCenterTab(tab.id)}>×</button>}
                  </div>)}
                </details>}
                <div className="sn-switcher-tabs" role="tablist">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={switcherFilter === "active"}
                    className={`sn-switcher-tab ${
                      switcherFilter === "active" ? "is-active" : ""
                    }`}
                    onClick={() => setSwitcherFilter("active")}
                  >
                    进行中 ({activeNotebooks.length})
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={switcherFilter === "archived"}
                    className={`sn-switcher-tab ${
                      switcherFilter === "archived" ? "is-active" : ""
                    }`}
                    onClick={() => setSwitcherFilter("archived")}
                  >
                    已归档 ({archivedNotebooks.length})
                  </button>
                </div>

                <div
                  key={switcherFilter}
                  className="sn-switcher-list sn-view-fade"
                >
                  {visibleSwitcherList.length === 0 ? (
                    <p className="sn-switcher-empty">
                      {switcherFilter === "active"
                        ? "暂无进行中的课程"
                        : "暂无已归档课程"}
                    </p>
                  ) : (
                    visibleSwitcherList.map((notebook) => {
                      const isSelected = notebook.id === selectedNotebookId
                      return (
                        <div
                          key={notebook.id}
                          className={`sn-switcher-row ${
                            isSelected ? "is-selected" : ""
                          }`}
                        >
                          <button
                            type="button"
                            className="sn-switcher-item"
                            aria-current={isSelected ? "true" : undefined}
                            onClick={() => handleSelectNotebook(notebook)}
                          >
                            <span className="sn-switcher-item-title">
                              {notebook.title}
                            </span>
                            {notebook.description && (
                              <span className="sn-switcher-item-desc">
                                {notebook.description}
                              </span>
                            )}
                          </button>
                          {notebook.archived && (
                            <button
                              type="button"
                              className="sn-btn sn-btn-ghost sn-btn-xs"
                              disabled={restoringId === notebook.id}
                              onClick={() => void handleRestoreNotebook(notebook)}
                            >
                              {restoringId === notebook.id ? "恢复中…" : "恢复"}
                            </button>
                          )}
                        </div>
                      )
                    })
                  )}
                </div>

                {selectedNotebook && <div className="sn-switcher-options">
                  {fusion !== "desktop" && (
                    <button
                      type="button"
                      className="sn-btn sn-btn-ghost sn-btn-sm"
                      onClick={() => { setSwitcherOpen(false); handleQuickOpenNotes() }}
                    >
                      <IconNote size={14} />
                      <span>笔记</span>
                    </button>
                  )}
                  {studioItems.filter(item => ["course-overview", "workspace-status"].includes(item.id)).map(item =>
                    <button key={item.id} data-studio-item-id={item.id} className="sn-btn sn-btn-ghost sn-btn-sm"
                      draggable onDragStart={e => e.dataTransfer.setData(STUDIO_DRAG_MIME, serializeStudioDragPayload(item))}
                      onClick={() => { setSwitcherOpen(false); handleOpenStudioItem(item) }}>
                      <StudioKindIcon kind={item.iconKind} size={14}/>{item.title}
                    </button>)}
                <button
                  type="button"
                  className="sn-btn sn-btn-ghost sn-btn-sm"
                  onClick={() => { setSwitcherOpen(false); openEditCourse(selectedNotebook) }}
                >
                  <IconEdit size={14} />
                  <span>编辑</span>
                </button>
                {selectedNotebook.archived ? (
                  <button
                    type="button"
                    className="sn-btn sn-btn-ghost sn-btn-sm"
                    disabled={restoringId === selectedNotebook.id}
                    onClick={() => void handleRestoreNotebook(selectedNotebook)}
                  >
                    <IconRestore size={14} />
                    <span>
                      {restoringId === selectedNotebook.id ? "恢复中…" : "恢复"}
                    </span>
                  </button>
                ) : (
                  <button
                    type="button"
                    className="sn-btn sn-btn-ghost sn-btn-sm"
                    onClick={() => {
                      setSwitcherOpen(false)
                      if (
                        typeof document !== "undefined" &&
                        document.activeElement instanceof HTMLElement
                      ) {
                        modalReturnFocusRef.current = document.activeElement
                      }
                      setArchiveError(null)
                      setArchiveTarget(selectedNotebook)
                    }}
                  >
                    <IconArchive size={14} />
                    <span>归档</span>
                  </button>
                )}
                </div>}
                <div className="sn-switcher-footer">
                  <button
                    type="button"
                    className="sn-btn sn-btn-primary sn-btn-full"
                    onClick={openCreateCourse}
                  >
                    <IconPlus size={14} />
                    <span>新建课程</span>
                  </button>
                </div>
              </div>
            </div>

            {selectedNotebook && (
              <div className="sn-course-actions">
                <CourseSkillBadge
                  notebookId={selectedNotebook.id}
                  notebookTitle={selectedNotebook.title}
                  disabled={selectedNotebook.archived}
                />
              </div>
            )}
          </div>

          {selectedNotebook && !selectedNotebook.archived && <CourseSearch key={selectedNotebook.id}
            notebookId={selectedNotebook.id}
            links={[
              { title: "课程首页", group: "页面", icon: House, open: handleOpenStartTab },
              { title: "课堂笔记", group: "页面", open: handleQuickOpenNotes },
              ...(startHubSourcesByNotebook[selectedNotebook.id] ?? getCachedSources(selectedNotebook.id) ?? [])
                .map(source => ({ title: source.filename, group: "资料", glyph: <SourceKindIcon kind={source.kind}/>, open: () => handleSelectSource(source.id, { pin: true }) })),
              ...Object.values(conversationsByNotebook[selectedNotebook.id] ?? {}).map(conv =>
                ({ title: conv.title || "未命名对话", group: "对话", open: () => handleOpenConversation(conv) })),
              ...studioItems.map(item => ({ title: item.title, group: "工具", keywords: item.subtitle, glyph: <StudioKindIcon kind={item.iconKind}/>,
                open: () => handleOpenStudioItem(item) })),
            ]}
            openNote={id => handleOpenNoteInEditor(selectedNotebook.id, id)}
            openResult={entry => openForgeResultTarget(entry.kind, entry.id, selectedNotebook.id, !prefs.forgeNewTab, entry.title)} />}
          <div className="sn-topbar-right">
            {isActiveCourseSelected && (
              <nav className="sn-quick-nav" aria-label="工作区快捷导航">
                <button
                  type="button"
                  className={`sn-quick-nav-btn${isReaderNavActive ? " is-active" : ""}`}
                  aria-pressed={isReaderNavActive}
                  onClick={handleQuickOpenReader}
                >
                  <IconBookOpen size={14} />
                  <span>阅读</span>
                </button>
                <button
                  type="button"
                  className={`sn-quick-nav-btn${isNotesNavActive ? " is-active" : ""}`}
                  aria-pressed={isNotesNavActive}
                  onClick={handleQuickOpenNotes}
                >
                  <IconNote size={14} />
                  <span>笔记</span>
                </button>
                <button
                  type="button"
                  className={`sn-quick-nav-btn${isConversationsNavActive ? " is-active" : ""}`}
                  aria-pressed={isConversationsNavActive}
                  onClick={()=>void handleQuickOpenConversations()}
                >
                  <IconChats size={14} />
                  <span>会话</span>
                </button>
                <button type="button" className="sn-quick-nav-btn" aria-pressed={activeTab?.kind==="studio" && activeTab.studioItemId==="study-book"} onClick={openTextbook}><BookMarked size={14}/><span>教材</span></button>
              </nav>
            )}

            {isActiveCourseSelected && (
              <span className="sn-topbar-sep sn-hide-mobile" aria-hidden="true" />
            )}

            {fusion!=="desktop" && mobilePane==="sources" && leftRailTab==="sources" &&
              <button className="sn-icon-btn" aria-pressed={sourceTools} aria-label="管理来源" onClick={()=>setSourceTools(!sourceTools)}>{sourceTools?"完成":"整理"}</button>}
            {mobileChat && mobilePane==="main" && !showChatWorkspace && <>
              <button type="button" className="sn-icon-btn" aria-label="会话列表" onClick={handleShowConversationDrawer}><FusionHistory size={19}/></button>
              <button type="button" className="sn-icon-btn" aria-label="新建对话" disabled={creatingQuickConv}
                onClick={()=>void handleQuickCreateConversation()}><FusionWrite size={19}/></button>
            </>}
            {!compactLayout && <button type="button" className="sn-icon-btn"
              title="切换明暗" aria-label="切换明暗" onClick={() => updatePrefs({ themeMode: theme === "dark" ? "light" : "dark" })}>
              {theme === "dark" ? <IconSun size={16}/> : <IconMoon size={16}/>}
            </button>}
            <button
              type="button"
              className="sn-btn sn-btn-secondary sn-btn-sm sn-settings-trigger"
              aria-label="设置"
              onClick={openSettingsDrawer}
            >
              <IconSettings size={15} />
              <span className="sn-hide-mobile">设置</span>
            </button>
          </div>
        </header>
        {reading && !tablet && bar.hidden && <ReaderRevealButton bar={bar} />}

        {statusNotice && (
          <div className="sn-toast" role="status" aria-live="polite">
            <span>{statusNotice}</span>
            <button
              type="button"
              className="sn-icon-btn"
              aria-label="关闭提示"
              onClick={() => setStatusNotice(null)}
            >
              <IconClose size={14} />
            </button>
          </div>
        )}

        <div ref={bodyRef} className="sn-body" style={bodyStyle}>
          {/* Left Pane: Sources & Conversations Merged Drawer */}
          <aside
            ref={sourcesPaneRef}
            id="sn-sources-pane"
            className="sn-pane sn-pane-sources"
            aria-label="左侧栏"
            aria-hidden={leftPaneHidden || undefined}
            inert={leftPaneHidden || undefined}
          >
            <div className="sn-pane-inner sn-pane-inner-left">
              {(() => {
                const nbId = selectedNotebook && !selectedNotebook.archived ? selectedNotebook.id : null
                const sourcesCount = nbId
                  ? (startHubSourcesByNotebook[nbId]?.length ?? cachedSourcesCount)
                  : 0
                const conversationsCount = nbId
                  ? Object.keys(conversationsByNotebook[nbId] ?? {}).length
                  : 0
                const streamingSet = nbId
                  ? new Set(Object.keys(streamingConvIdsByNotebook[nbId] ?? {}))
                  : undefined
                const hasStreamingConversation = Boolean(streamingSet && streamingSet.size > 0)
                return (
                  <>
                    <div className="sn-pane-head sn-left-pane-head">
                      <LeftRailSegmentedTabs
                        activeTab={leftRailTab}
                        sourcesCount={sourcesCount}
                        conversationsCount={conversationsCount}
                        hasStreamingConversation={hasStreamingConversation}
                        showNotes={!compactLayout}
                        onSelect={tab=>tab==="conversations"?handleShowConversationDrawer():tab==="notes"&&!isNotesVisible?handleQuickOpenNotes():setLeftRailTab(tab)}
                      />
                      <button
                        ref={collapseLeftBtnRef}
                        type="button"
                        className="sn-icon-btn sn-pane-collapse-btn"
                        aria-label="折叠来源栏"
                        aria-controls="sn-sources-pane"
                        aria-expanded={!prefs.leftCollapsed}
                        title="折叠左侧栏"
                        onClick={() => handleCollapseSidePane("left")}
                      >
                        <IconPanelLeft size={15} />
                      </button>
                    </div>
                    <div className="sn-left-drawer-body">
                      {loadingNotebooks ? (
                        <div className="sn-pane-scroll">
                          <div className="sn-empty-inline" role="status">
                            正在加载…
                          </div>
                        </div>
                      ) : !selectedNotebook ? (
                        <div className="sn-pane-scroll">
                          <div className="sn-empty-inline">请先选择或新建课程。</div>
                        </div>
                      ) : selectedNotebook.archived ? (
                        <div className="sn-pane-scroll">
                          <div className="sn-empty-inline">
                            课程已归档，恢复后可浏览来源与历史对话。
                          </div>
                        </div>
                      ) : (
                        <>
                          <div
                            className={`sn-left-panel-slot${leftRailTab === "sources" ? "" : " is-hidden"}`}
                            hidden={leftRailTab !== "sources"}
                          >
                            <button type="button" className="sn-home-link" onClick={handleOpenStartTab}
                              aria-current={!forgePreviewVisible && (!activeTab || activeTab.kind === "start") ? "page" : undefined}>
                              <House size={16}/>课程首页
                            </button>
                            {slots?.renderSources ? (
                              <div key={`sources-${selectedNotebook.id}`} className="sn-slot-host">
                                {slots.renderSources({
                                  notebookId: selectedNotebook.id,
                                  selectedSourceId,
                                  refreshVersion: sourcesRefreshByNotebook[selectedNotebook.id] ?? 0,
                                  onSelectSource: handleSelectSource,
                                  onPinSource: handlePinSource,
                                  confirmSourceDeletion: (ids) =>
                                    !ids.some(id => dirtySources.current.get(selectedNotebook.id)?.has(id)) ||
                                    window.confirm("选中的资料有未保存的改动，确定放弃改动并删除资料？"),
                                  onSourceDeleted: (sourceId) =>
                                    handleSourceDeleted(selectedNotebook.id, sourceId),
                                  onNotes: handleQuickOpenNotes,
                                  organizing: fusion!=="desktop" && sourceTools,
                                  onOpenNote: (noteId) =>
                                    handleOpenNoteInEditor(selectedNotebook.id, noteId),
                                  onOpenObsidianMount: remote || fusion!=="desktop" ? undefined : () => setObsidianMountOpen(true),
                                })}
                              </div>
                            ) : (
                              <div className="sn-empty-inline">
                                来源库将在资料模块接入后显示。
                              </div>
                            )}
                          </div>
                          <div
                            className={`sn-left-panel-slot${leftRailTab === "conversations" ? "" : " is-hidden"}`}
                            hidden={leftRailTab !== "conversations"}
                          >
                            <button type="button" className="sn-home-link" onClick={handleOpenStartTab}>
                              <House size={16}/>课程首页
                            </button>
                            {slots?.renderConversationsDrawer ? (
                              <div key={`convs-${selectedNotebook.id}`} className="sn-slot-host">
                                {slots.renderConversationsDrawer({
                                  notebookId: selectedNotebook.id,
                                  refreshVersion: conversationRefreshByNotebook[selectedNotebook.id] ?? 0,
                                  openConversationIds,
                                  activeConversationId,
                                  streamingConversationIds: streamingSet,
                                  onOpenConversation: handleOpenConversation,
                                  onOpenRegularConversation: handleOpenRegularConversation,
                                  onSplitOpenConversation: handleSplitOpenConversation,
                                  onConversationsLoaded: (list) =>
                                    handleConversationsLoaded(selectedNotebook.id, list),
                                  onConversationRenamed: (updated) =>
                                    handleConversationRenamed(selectedNotebook.id, updated),
                                  onConversationDeleted: (convId) =>
                                    handleConversationDeleted(selectedNotebook.id, convId),
                                  onConversationMetaChanged: (updated) =>
                                    handleConversationMetaChanged(selectedNotebook.id, updated),
                                })}
                              </div>
                            ) : (
                              <div className="sn-empty-inline">对话模块未接入。</div>
                            )}
                            <div ref={setReferenceHost}/>
                          </div>
                          {!compactLayout && <div ref={setNotesRail} className="sn-left-panel-slot sn-notes-rail"
                            hidden={leftRailTab!=="notes"}/>}
                        </>
                      )}
                      {selectedNotebook && !selectedNotebook.archived && <div className="sn-home-collections">
                        {studioItems.filter(item => ["mistakes","bookmarks","course-memories","analytics"].includes(item.id)).map(item => {
                          const counts = forgeSummaryByNotebook[selectedNotebook.id]
                          const count = counts ? (item.kind === "mistakes" ? counts.active_mistakes : item.kind === "bookmarks" ? counts.bookmarks_count : null) : null
                          return <button key={item.id} type="button" data-studio-item-id={item.id}
                            title={count !== null ? `${item.title}（${count}）` : item.title}
                            draggable
                            onDragStart={event => {
                              event.dataTransfer.effectAllowed = "copy"
                              event.dataTransfer.setData(STUDIO_DRAG_MIME, serializeStudioDragPayload(item))
                            }}
                            onClick={() => handleOpenStudioItem(item)}
                            onAuxClick={e=>{if(e.button===1)handlePinStudioItem(item)}}
                            onDoubleClick={() => handlePinStudioItem(item)}
                          >
                            <StudioKindIcon kind={item.iconKind}/>{item.title}
                            {count !== null && <small aria-hidden="true">{count}</small>}
                          </button>
                        })}
                      </div>}
                    </div>
                  </>
                )
              })()}
            </div>
          </aside>

          {/* Center Pane: Browser Multi-Tab Workspace + Dual Splitters */}
          <main
            className={`sn-pane sn-pane-main${studioDropActive ? " is-studio-drop-target" : ""}`}
            aria-hidden={mainPaneHidden || undefined}
            inert={mainPaneHidden || undefined}
            onDragOver={handleCenterDragOver}
            onDragLeave={handleCenterDragLeave}
            onDrop={handleCenterDrop}
          >
            {!prefs.leftCollapsed && (
              <div
                role="separator"
                aria-orientation="vertical"
                aria-label="调整来源栏宽度"
                aria-valuemin={clampedWidths.minLeft}
                aria-valuemax={clampedWidths.maxLeft}
                aria-valuenow={clampedWidths.leftWidth}
                tabIndex={0}
                title="拖动或使用左右方向键调整来源栏宽度，按 0 或双击恢复默认"
                className={`sn-resizer sn-resizer-left${resizingState === "left" ? " is-dragging" : ""}`}
                onPointerDown={(e) => beginResizeDrag("left", e)}
                onPointerMove={(e) => moveResizeDrag("left", e)}
                onPointerUp={endResizeDrag}
                onPointerCancel={endResizeDrag}
                onLostPointerCapture={endResizeDrag}
                onBlur={endResizeDrag}
                onDoubleClick={() => {
                  triggerInstantResizeFlag()
                  updatePrefs({ leftWidth: DEFAULT_LEFT_WIDTH })
                }}
                onKeyDown={(e) => handleResizerKeyDown("left", e)}
              >
                <span className="sn-resizer-pill" aria-hidden="true" />
                {resizingState === "left" && (
                  <span className="sn-resizer-readout sn-mono" aria-hidden="true">
                    {clampedWidths.leftWidth} px
                  </span>
                )}
              </div>
            )}

            {!prefs.rightCollapsed && (
              <div
                role="separator"
                aria-orientation="vertical"
                aria-label="调整 Forge 栏宽度"
                aria-valuemin={clampedWidths.minRight}
                aria-valuemax={clampedWidths.maxRight}
                aria-valuenow={clampedWidths.rightWidth}
                tabIndex={0}
                title="拖动或使用左右方向键调整 Forge 栏宽度，按 0 或双击恢复默认"
                className={`sn-resizer sn-resizer-right${resizingState === "right" ? " is-dragging" : ""}`}
                onPointerDown={(e) => beginResizeDrag("right", e)}
                onPointerMove={(e) => moveResizeDrag("right", e)}
                onPointerUp={endResizeDrag}
                onPointerCancel={endResizeDrag}
                onLostPointerCapture={endResizeDrag}
                onBlur={endResizeDrag}
                onDoubleClick={() => {
                  triggerInstantResizeFlag()
                  updatePrefs({ rightWidth: DEFAULT_RIGHT_WIDTH })
                }}
                onKeyDown={(e) => handleResizerKeyDown("right", e)}
              >
                <span className="sn-resizer-pill" aria-hidden="true" />
                {resizingState === "right" && (
                  <span className="sn-resizer-readout sn-mono" aria-hidden="true">
                    {clampedWidths.rightWidth} px
                  </span>
                )}
              </div>
            )}

            {loadingNotebooks ? (
              <>
                {(prefs.leftCollapsed || prefs.rightCollapsed) && (
                  <div className="sn-restore-strip">
                    {prefs.leftCollapsed && (
                      <button
                        ref={restoreLeftBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开来源栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("left")}
                      >
                        <IconPanelLeft size={14} />
                        <span>来源</span>
                      </button>
                    )}
                    <span className="sn-restore-spacer" />
                    {prefs.rightCollapsed && (
                      <button
                        ref={restoreRightBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开 Forge 栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("right")}
                      >
                        <span>Forge</span>
                        <IconPanelRight size={14} />
                      </button>
                    )}
                  </div>
                )}
                <div className="sn-center-state" role="status">
                  <TideRingLoader size={22} label="正在加载课程工作区" />
                  <p>正在加载课程工作区…</p>
                </div>
              </>
            ) : loadError ? (
              <>
                {(prefs.leftCollapsed || prefs.rightCollapsed) && (
                  <div className="sn-restore-strip">
                    {prefs.leftCollapsed && (
                      <button
                        ref={restoreLeftBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开来源栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("left")}
                      >
                        <IconPanelLeft size={14} />
                        <span>来源</span>
                      </button>
                    )}
                    <span className="sn-restore-spacer" />
                    {prefs.rightCollapsed && (
                      <button
                        ref={restoreRightBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开 Forge 栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("right")}
                      >
                        <span>Forge</span>
                        <IconPanelRight size={14} />
                      </button>
                    )}
                  </div>
                )}
                <div className="sn-center-state" role="alert">
                  <h1 className="sn-state-title">无法加载课程</h1>
                  <p className="sn-state-desc">{loadError}</p>
                  <button
                    type="button"
                    className="sn-btn sn-btn-primary"
                    onClick={() => setRefreshNonce((n) => n + 1)}
                  >
                    重试
                  </button>
                </div>
              </>
            ) : !selectedNotebook ? (
              <>
                {(prefs.leftCollapsed || prefs.rightCollapsed) && (
                  <div className="sn-restore-strip">
                    {prefs.leftCollapsed && (
                      <button
                        ref={restoreLeftBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开来源栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("left")}
                      >
                        <IconPanelLeft size={14} />
                        <span>来源</span>
                      </button>
                    )}
                    <span className="sn-restore-spacer" />
                    {prefs.rightCollapsed && (
                      <button
                        ref={restoreRightBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开 Forge 栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("right")}
                      >
                        <span>Forge</span>
                        <IconPanelRight size={14} />
                      </button>
                    )}
                  </div>
                )}
                <div className="sn-center-state">
                  {firstLaunch && <div className="sn-brand-mark sn-first-mark" />}
                  <h1 className="sn-state-title">{firstLaunch ? "欢迎使用 ExamNotebook" : "开始一门课程"}</h1>
                  {welcomeChat && <p className="sn-state-desc">默认对话 · {welcomeChat}</p>}
                  <p className="sn-state-desc">
                    为每门课建一个专属空间，上传讲义或课件后即可随时问答、整理笔记、刷题与复习。
                  </p>
                  <div className="sn-state-actions">
                    {firstLaunch && <button className="sn-btn sn-btn-primary" onClick={() => setGuideStep(0)}>开始引导</button>}
                    <button
                      type="button"
                      className={firstLaunch ? "sn-btn sn-btn-secondary" : "sn-btn sn-btn-primary"}
                      onClick={openCreateCourse}
                    >
                      <IconPlus size={14} />
                      <span>新建课程</span>
                    </button>
                    {archivedNotebooks.length > 0 && (
                      <button
                        type="button"
                        className="sn-btn sn-btn-secondary"
                        onClick={() => {
                          setSwitcherFilter("archived")
                          setSwitcherOpen(true)
                        }}
                      >
                        查看已归档 ({archivedNotebooks.length})
                      </button>
                    )}
                  </div>
                </div>
              </>
            ) : selectedNotebook.archived ? (
              <>
                {(prefs.leftCollapsed || prefs.rightCollapsed) && (
                  <div className="sn-restore-strip">
                    {prefs.leftCollapsed && (
                      <button
                        ref={restoreLeftBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开来源栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("left")}
                      >
                        <IconPanelLeft size={14} />
                        <span>来源</span>
                      </button>
                    )}
                    <span className="sn-restore-spacer" />
                    {prefs.rightCollapsed && (
                      <button
                        ref={restoreRightBtnRef}
                        type="button"
                        className="sn-restore-btn"
                        aria-label="展开 Forge 栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("right")}
                      >
                        <span>Forge</span>
                        <IconPanelRight size={14} />
                      </button>
                    )}
                  </div>
                )}
                <div className="sn-archived-view">
                  <div className="sn-archived-card">
                    <span className="sn-tag-archived">已归档课程</span>
                    <h1 className="sn-archived-title">{selectedNotebook.title}</h1>
                    {selectedNotebook.description && (
                      <p className="sn-archived-desc">
                        {selectedNotebook.description}
                      </p>
                    )}
                    <p className="sn-archived-meta">
                      最近更新：
                      <span className="sn-mono">
                        {formatTimestamp(selectedNotebook.updated_at)}
                      </span>
                    </p>
                    <p className="sn-archived-note">
                      归档期间来源、笔记与会话处于只读封存状态，恢复后可继续使用。
                    </p>
                    <div className="sn-state-actions">
                      <button
                        type="button"
                        className="sn-btn sn-btn-primary"
                        disabled={restoringId === selectedNotebook.id}
                        onClick={() =>
                          void handleRestoreNotebook(selectedNotebook)
                        }
                      >
                        <IconRestore size={14} />
                        <span>
                          {restoringId === selectedNotebook.id
                            ? "正在恢复…"
                            : "恢复课程"}
                        </span>
                      </button>
                      <button
                        type="button"
                        className="sn-btn sn-btn-secondary"
                        onClick={() => openEditCourse(selectedNotebook)}
                      >
                        <IconEdit size={14} />
                        <span>编辑信息</span>
                      </button>
                    </div>
                  </div>
                </div>
              </>
            ) : (
              <>
                <div className="sn-tabbar">
                  {prefs.leftCollapsed && (
                    <button
                      ref={restoreLeftBtnRef}
                      type="button"
                      className="sn-restore-btn sn-restore-left"
                      aria-label="展开来源栏"
                      aria-expanded={false}
                      onClick={() => handleExpandSidePane("left")}
                    >
                      <IconPanelLeft size={14} />
                      <span>{leftRailTab === "conversations" ? "对话" : leftRailTab==="notes"?"笔记":"来源"}</span>
                    </button>
                  )}

                  <div
                    className="sn-tabbar-scroll"
                    role="tablist"
                    aria-label="工作区标签页"
                    data-workspace-tab-strip="true"
                  >
                    {!currentNotebookTabs.tabs.some(t => t.kind === "start") && (
                      <button type="button" role="tab" className="sn-tab-home" id={tabsIdPrefix+"-home"} aria-controls={tabsIdPrefix+"-home-panel"} aria-selected={!activeTab} onClick={handleOpenStartTab}>
                        <House size={15}/>课程首页
                      </button>
                    )}
                    {currentNotebookTabs.tabs.map((tab, index) => {
                      const selected = activeTab?.id === tab.id
                      const splitPaneIdx: 0 | 1 | null = activeSplit
                        ? activeSplit.paneTabIds[0] === tab.id
                          ? 0
                          : activeSplit.paneTabIds[1] === tab.id
                            ? 1
                            : null
                        : null
                      const isSplitSecondary =
                        splitPaneIdx !== null && !selected
                      const splitPosLabel =
                        splitPaneIdx === null ? null : splitPositionLabels[splitPaneIdx]
                      const encodedId = encodeDomIdPart(tab.id)
                      const domTabId = `${tabsIdPrefix}-tab-${encodedId}`
                      const domPanelId = `${tabsIdPrefix}-panel-${encodedId}`
                      const splitDesc =
                        splitPosLabel !== null
                          ? `，${splitPosLabel}侧窗格`
                          : ""
                      return (
                        <div
                          key={`${tab.notebookId}:${tab.id}`}
                          className={`sn-browser-tab${selected ? " is-active" : ""}${isSplitSecondary ? " is-split-secondary" : ""}${tab.pinned ? " is-pinned" : tab.preview ? " is-ephemeral" : ""}`}
                          data-tab-kind={tab.kind}
                          data-pinned={tab.pinned ? "true" : "false"}
                          data-split-pane={
                            splitPaneIdx !== null ? String(splitPaneIdx) : undefined
                          }
                          data-workspace-tab-row={tab.id}
                          onContextMenu={(e) => {
                            e.preventDefault()
                            openTabMenuAt(
                              tab,
                              index,
                              currentNotebookTabs.tabs.length,
                              e.currentTarget.getBoundingClientRect(),
                              tabButtonRefs.current[tab.id],
                            )
                          }}
                        >
                          <button
                            ref={(node) => {
                              tabButtonRefs.current[tab.id] = node
                            }}
                            id={domTabId}
                            type="button"
                            role="tab"
                            aria-selected={selected}
                            aria-controls={domPanelId}
                            aria-description={
                              (tab.pinned
                                ? "已固定标签"
                                : tab.preview ? "临时预览，双击或打开标签菜单可固定" : "普通标签，双击或打开标签菜单可固定") +
                              splitDesc
                            }
                            tabIndex={selected ? 0 : -1}
                            className="sn-browser-tab-trigger"
                            data-workspace-tab-drag={tab.id}
                            title={
                              (tab.pinned
                                ? `${tab.title}（已固定）`
                                : `${tab.title}（${tab.preview ? "临时预览，" : ""}双击可固定）`) +
                              splitDesc
                            }
                            onClick={() => {
                              setForgePreview(undefined)
                              applyTabMutation(selectedNotebook.id, (cur) =>
                                focusTab(cur, tab.id),
                              )
                            }}
                            onDoubleClick={() => handlePinCenterTab(tab.id)}
                            onAuxClick={(e) => {
                              if (e.button === 1) {
                                e.preventDefault()
                                handlePinCenterTab(tab.id)
                              }
                            }}
                            onKeyDown={(e) =>
                              handleCenterTabKeyDown(e, index, tab)
                            }
                          >
                            <span className="sn-browser-tab-icon" aria-hidden="true">
                              {renderCenterTabIcon(tab)}
                            </span>
                            <span className="sn-browser-tab-title">
                              {tab.title}
                            </span>
                            {splitPosLabel && (
                              <span
                                className={`sn-browser-tab-split-mark${selected ? " is-focused" : ""}`}
                                aria-hidden="true"
                              >
                                {splitPosLabel}
                              </span>
                            )}
                            {tab.pinned ? (
                              <span
                                className="sn-browser-tab-pin-mark"
                                aria-hidden="true"
                              >
                                <IconPin size={10} filled />
                              </span>
                            ) : tab.preview ? (
                              <span
                                className="sn-browser-tab-ephemeral-mark"
                                aria-hidden="true"
                              >
                                临时
                              </span>
                            ) : null}
                          </button>
                          <button
                            type="button"
                            className="sn-browser-tab-menu-btn"
                            aria-haspopup="menu"
                            aria-expanded={tabMenu?.tabId === tab.id}
                            aria-label={`标签菜单 ${tab.title}`}
                            title={`标签菜单 ${tab.title}`}
                            onClick={(e) => {
                              if (tabMenu?.tabId === tab.id) {
                                setTabMenu(null)
                                return
                              }
                              openTabMenuAt(
                                tab,
                                index,
                                currentNotebookTabs.tabs.length,
                                e.currentTarget.getBoundingClientRect(),
                                e.currentTarget,
                              )
                            }}
                          >
                            <IconMore size={12} />
                          </button>
                          <button
                            type="button"
                            className="sn-browser-tab-close"
                            aria-label={`关闭 ${tab.title}`}
                            title={`关闭 ${tab.title}`}
                            onClick={() => handleCloseCenterTab(tab.id)}
                          >
                            <IconClose size={11} />
                          </button>
                        </div>
                      )
                    })}
                  </div>

                  <div className="sn-tabbar-actions">
                    {fusion==="desktop" && <button className="sn-icon-btn" aria-label="已打开标签" onClick={()=>{setTabQuery("");setTabList(true)}}>⌄</button>}
                    {tabList && <ChatSheet dismiss={()=>setTabList(false)} className="fusion-open-tabs" aria-label="已打开标签">
                      <header><strong>已打开标签</strong>
                        <button type="button" aria-label="关闭标签列表" onClick={()=>setTabList(false)}>×</button>
                      </header>
                      <input ref={node=>node?.setAttribute("autofocus","")} type="search" aria-label="搜索已打开标签" placeholder="搜索已打开标签"
                        onKeyDown={e=>{if(e.key==="Escape"){e.preventDefault();e.stopPropagation();setTabList(false)}}}
                        value={tabQuery} onChange={e=>setTabQuery(e.target.value)}/>
                      <div className="tab-batch">
                        {(["关闭其他","关闭右侧","关闭未固定"] as const).map(label =>
                          <button key={label} type="button" onClick={()=>closeBatch(label)}>{label}</button>)}
                      </div>
                      <div className="tab-results">
                        {currentNotebookTabs.tabs.filter(t=>t.title.toLowerCase().includes(tabQuery.trim().toLowerCase())).map(t=>
                          <div className="tab-result" key={t.id}>
                            <button type="button" title={t.title} aria-current={t.id===activeTab?.id || undefined}
                              onClick={()=>{applyTabMutation(t.notebookId,s=>focusTab(s,t.id));setTabList(false)}}>{t.title}</button>
                            {t.pinned ? <small>已固定</small> : t.closable && <button type="button" aria-label={"关闭 "+t.title}
                              onClick={()=>handleCloseCenterTab(t.id)}>关闭</button>}
                          </div>)}
                      </div>
                    </ChatSheet>}
                    {returnToThread && activeTab?.kind === "source" && returnToThread.course === selectedNotebook.id &&
                      activeTab.sourceId === returnToThread.source && currentNotebookTabs.tabs.some(t => t.id === returnToThread.tabId) &&
                      <button type="button" className="sn-return-thread" onClick={() => {
                        applyTabMutation(selectedNotebook.id, current => focusTab(current, returnToThread.tabId))
                        setReturnToThread(undefined)
                      }}>{returnToThread.label ?? "返回对话"}</button>}
                    {!compactLayout && <button type="button" className="sn-icon-btn" aria-pressed={focusMode}
                      title={focusMode ? "退出专注 (Esc)" : "专注阅读"} aria-label={focusMode ? "退出专注" : "专注阅读"}
                      onClick={() => setFocusMode(prev => !prev)}>
                      {focusMode ? <Minimize size={15}/> : <Maximize size={15}/>}
                    </button>}
                    <button
                      ref={newConvBtnRef}
                      type="button"
                      className="sn-tabbar-add-btn"
                      aria-label="打开新标签页"
                      title="打开新标签页"
                      onClick={handleOpenStartTab}
                    >
                      <IconPlus size={14} />
                    </button>

                    <div className="sn-mobile-quick-actions">
                      {supports("forge") && activeTab?.kind==="source" && <button className="sn-btn" onClick={()=>setNewForge({course:activeTab.notebookId,ids:[activeTab.sourceId]})}>带入 Forge</button>}
                      <button
                        type="button"
                        className={`sn-icon-btn${isNotesNavActive ? " is-active" : ""}`}
                        aria-label="打开笔记"
                        title="笔记"
                        onClick={handleQuickOpenNotes}
                      >
                        <IconNote size={15} />
                      </button>
                      <button
                        type="button"
                        className={`sn-icon-btn${leftRailTab === "conversations" && !leftPaneHidden ? " is-active" : ""}`}
                        aria-label="打开会话列表"
                        title="会话列表"
                        onClick={handleShowConversationDrawer}
                      >
                        <IconChats size={15} />
                      </button>
                      <button
                        type="button"
                        className="sn-icon-btn"
                        aria-label="编辑当前课程"
                        onClick={() => openEditCourse(selectedNotebook)}
                      >
                        <IconEdit size={15} />
                      </button>
                      <button
                        type="button"
                        className="sn-icon-btn"
                        aria-label="归档当前课程"
                        onClick={() => {
                          setArchiveError(null)
                          setArchiveTarget(selectedNotebook)
                        }}
                      >
                        <IconArchive size={15} />
                      </button>
                    </div>

                    {prefs.rightCollapsed && (
                      <button
                        ref={restoreRightBtnRef}
                        type="button"
                        className="sn-restore-btn sn-restore-right"
                        aria-label="展开 Forge 栏"
                        aria-expanded={false}
                        onClick={() => handleExpandSidePane("right")}
                      >
                        <span>Forge</span>
                        <IconPanelRight size={14} />
                      </button>
                    )}
                  </div>
                </div>

                <div
                  key={selectedNotebook.id}
                  ref={mainViewportRef}
                  className="sn-main-viewport"
                  data-workspace-tab-content="true"
                >
                  {studioDropActive && (
                    <div className="sn-drop-overlay" aria-hidden="true">
                      <span>松开以在中间标签页打开 Forge 内容</span>
                    </div>
                  )}

                  {!currentNotebookTabs.tabs.some(t=>t.kind==="start") &&
                    <div role="tabpanel" id={tabsIdPrefix+"-home-panel"} aria-labelledby={tabsIdPrefix+"-home"}
                      hidden={!!activeTab || forgePreviewVisible} style={{height:"100%",minHeight:0}}>
                      {currentNotebookTabs.tabs.length === 0 && !forgePreviewVisible && (
                        opening?.course === selectedNotebook.id
                          ? <div className="sn-center-state" role="status">
                              {opening.failed
                                ? <button className="sn-btn" onClick={()=>void handleQuickOpenConversations()}>重试打开对话</button>
                                : <span className="sn-opening-course">正在打开 {selectedNotebook.title} 的对话…</span>}
                            </div>
                          : renderCourseStartHub()
                      )}
                    </div>}

                  {forgePreview?.notebookId === selectedNotebook.id && (() => {
                    const item = studioItems.find((entry) => entry.id === forgePreview.studioId)
                    if (!item) return null
                    const content = renderCenterTabPanel({
                      id: studioTabId(item.id), kind: "studio", notebookId: selectedNotebook.id,
                      studioItemId: item.id, studioKind: item.kind, title: item.title, closable: true, pinned: false,
                    }, forgePreview.focus)
                    return <section key={studioTabId(item.id, forgePreview.focus.id ?? undefined)}
                      className="sn-forge-inline-reader" data-testid="forge-inline-reader" aria-label="成果预览"
                      hidden={!forgePreviewVisible} inert={!forgePreviewVisible || undefined}>
                      <button type="button" className="sn-btn sn-btn-ghost" autoFocus onClick={() => {
                        setForgePreview(undefined)
                        if (compactLayout) setMobilePane("studio")
                      }}>关闭成果预览</button>
                      <PaneActive.Provider value={fusion === "desktop" || (!!forgePreviewVisible && !mainPaneHidden)}>
                      {TabZoomBoundary
                        ? <TabZoomBoundary tabId={`forge-preview:${item.id}`} enabled={Boolean(forgePreviewVisible && centerInteractive)}>{content}</TabZoomBoundary>
                        : content}
                      </PaneActive.Provider>
                    </section>
                  })()}

                  {(currentNotebookTabs.tabs.length > 0 || showNotesHost) && (
                    <div
                      data-expanded={tablet && isDualSplitVisible ? expanded : undefined}
                      className={`sn-split-host${splitResizing ? " is-split-resizing" : ""}`}
                      hidden={currentNotebookTabs.tabs.length === 0}
                      inert={Boolean(forgePreviewVisible) || undefined}
                      data-split-active={activeSplit ? "true" : "false"}
                      data-split-mode={
                        activeSplit && splitLayout
                          ? splitLayout.mode
                          : "single"
                      }
                      style={
                        isDualSplitVisible && splitLayout
                          ? ({
                              "--sn-split-p0": `${splitLayout.clampedRatio}fr`,
                              "--sn-split-p1": `${Math.max(0.01, 1 - splitLayout.clampedRatio)}fr`,
                            } as CSSProperties)
                          : undefined
                      }
                    >
                      {activeSplit &&
                        splitLayout &&
                        splitLayout.mode === "single-fallback" &&
                        pane0Tab &&
                        pane1Tab && (
                          <div
                            className="sn-split-fallback-bar"
                            role="toolbar"
                            aria-label="分屏窗格切换"
                          >
                            <div className="sn-split-fallback-tabs">
                              {([pane0Tab, pane1Tab] as const).map(
                                (paneTab, pIdx) => {
                                  const idx = pIdx as 0 | 1
                                  const active = activeSplit.activePane === idx
                                  return (
                                    <button
                                      key={paneTab.id}
                                      type="button"
                                      className={`sn-split-fallback-btn${active ? " is-active" : ""}`}
                                      aria-pressed={active}
                                      onClick={() => handleFocusSplitPane(idx)}
                                    >
                                      <span
                                        className="sn-split-pane-icon"
                                        aria-hidden="true"
                                      >
                                        {renderCenterTabIcon(paneTab)}
                                      </span>
                                      <span className="sn-split-fallback-title">
                                        {paneTab.title}
                                      </span>
                                    </button>
                                  )
                                },
                              )}
                            </div>
                            <div className="sn-split-fallback-actions">
                              <button
                                type="button"
                                className="sn-icon-btn sn-split-pane-btn"
                                aria-haspopup="menu"
                                aria-expanded={
                                  paneMenu?.paneIndex === activeSplit.activePane
                                }
                                aria-label="分屏窗格操作"
                                title="分屏窗格操作"
                                onClick={(e) => {
                                  const activePaneTab =
                                    activeSplit.activePane === 0
                                      ? pane0Tab
                                      : pane1Tab
                                  if (
                                    paneMenu?.paneIndex ===
                                    activeSplit.activePane
                                  ) {
                                    setPaneMenu(null)
                                    return
                                  }
                                  openPaneMenuAt(
                                    activeSplit.activePane,
                                    activePaneTab,
                                    e.currentTarget.getBoundingClientRect(),
                                    e.currentTarget,
                                  )
                                }}
                              >
                                <IconMore size={14} />
                              </button>
                              <button
                                type="button"
                                className="sn-icon-btn sn-split-pane-btn"
                                aria-label="退出分屏"
                                title="退出分屏"
                                onClick={handleExitSplitMode}
                              >
                                <IconExitSplit size={14} />
                              </button>
                            </div>
                          </div>
                        )}

                      {isDualSplitVisible &&
                        activeSplit &&
                        splitLayout &&
                        pane0Tab &&
                        pane1Tab && (
                          <>
                            {([pane0Tab, pane1Tab] as const).map(
                              (paneTab, pIdx) => {
                                const idx = pIdx as 0 | 1
                                const isFocused = activeSplit.activePane === idx
                                const panePosLabel = `${splitPositionLabels[idx]}侧`
                                const headerGridStyle: CSSProperties =
                                  splitLayout.mode === "horizontal"
                                    ? {
                                        gridColumn: idx === 0 ? "1" : "3",
                                        gridRow: "1",
                                      }
                                    : {
                                        gridColumn: "1",
                                        gridRow: idx === 0 ? "1" : "4",
                                      }
                                return (
                                  <div
                                    key={`pane-head:${idx}`}
                                    className={`sn-split-pane-head${isFocused ? " is-active" : ""}`}
                                    data-pane-index={String(idx)}
                                    data-pane-active={
                                      isFocused ? "true" : "false"
                                    }
                                    style={headerGridStyle}
                                    onPointerDown={() => {
                                      if (!isFocused) handleFocusSplitPane(idx)
                                    }}
                                  >
                                    {tablet && idx===1 && (pane0Tab?.kind==="source" || pane0Tab?.kind==="studio") &&
                                      <div className="fusion-side-tabs">
                                        <button onClick={()=>void handleQuickOpenConversations()} aria-pressed={paneTab.kind==="conversation"}>AI</button>
                                        <button onClick={handleQuickOpenNotes} aria-pressed={paneTab.kind==="notes"}>笔记</button>
                                        <button onClick={showOutline}>目录</button>
                                      </div>}
                                    {tablet && idx===1 && paneTab.kind==="conversation" && <div className="fusion-side-actions">
                                      <button className="sn-icon-btn" aria-label="会话列表" onClick={handleShowConversationDrawer}><FusionHistory size={19}/></button>
                                      <button className="sn-icon-btn" aria-label="新建对话" disabled={creatingQuickConv} onClick={()=>void handleQuickCreateConversation()}><FusionWrite size={19}/></button>
                                    </div>}
                                    <button
                                      type="button"
                                      className="sn-split-pane-focus-btn"
                                      aria-pressed={isFocused}
                                      aria-label={`${panePosLabel}窗格：${paneTab.title}${isFocused ? "（当前焦点）" : ""}`}
                                      title={paneTab.title}
                                      onClick={() => handleFocusSplitPane(idx)}
                                    >
                                      <span
                                        className="sn-split-pane-icon"
                                        aria-hidden="true"
                                      >
                                        {renderCenterTabIcon(paneTab)}
                                      </span>
                                      <span className="sn-split-pane-title">
                                        {paneTab.title}
                                      </span>
                                      {paneTab.kind === "note-readonly" && (
                                        <span className="sn-split-pane-readonly-badge">
                                          只读
                                        </span>
                                      )}
                                    </button>
                                    <div className="sn-split-pane-actions">
                                      {tablet && <button type="button" className="sn-icon-btn"
                                        onPointerDown={event=>event.stopPropagation()}
                                        aria-label={expanded === idx ? "还原分栏" : panePosLabel+"全屏"}
                                        onClick={() => {handleFocusSplitPane(idx); setExpanded(expanded === idx ? null : idx)}}>
                                        {expanded === idx ? <Minimize size={18}/> : <Maximize size={18}/>}
                                      </button>}
                                      <button
                                        type="button"
                                        className="sn-icon-btn sn-split-pane-btn"
                                        aria-haspopup="menu"
                                        aria-expanded={
                                          paneMenu?.paneIndex === idx
                                        }
                                        aria-label={`${panePosLabel}窗格操作`}
                                        title={`${panePosLabel}窗格操作`}
                                        onClick={(e) => {
                                          e.stopPropagation()
                                          if (paneMenu?.paneIndex === idx) {
                                            setPaneMenu(null)
                                            return
                                          }
                                          openPaneMenuAt(
                                            idx,
                                            paneTab,
                                            e.currentTarget.getBoundingClientRect(),
                                            e.currentTarget,
                                          )
                                        }}
                                      >
                                        <IconMore size={14} />
                                      </button>
                                      {isFocused && (
                                        <button
                                          type="button"
                                          className="sn-icon-btn sn-split-pane-btn"
                                          aria-label="退出分屏"
                                          title="退出分屏"
                                          onClick={(e) => {
                                            e.stopPropagation()
                                            handleExitSplitMode()
                                          }}
                                        >
                                          <IconExitSplit size={14} />
                                        </button>
                                      )}
                                    </div>
                                  </div>
                                )
                              },
                            )}

                            <div
                              role="separator"
                              aria-orientation={
                                splitLayout.mode === "horizontal"
                                  ? "vertical"
                                  : "horizontal"
                              }
                              aria-label="调整分屏比例"
                              aria-valuemin={Math.round(
                                splitLayout.minRatio * 100,
                              )}
                              aria-valuemax={Math.round(
                                splitLayout.maxRatio * 100,
                              )}
                              aria-valuenow={Math.round(
                                splitLayout.clampedRatio * 100,
                              )}
                              aria-valuetext={`${Math.round(splitLayout.clampedRatio * 100)}% / ${100 - Math.round(splitLayout.clampedRatio * 100)}%`}
                              tabIndex={0}
                              title="拖动或使用方向键调整分屏比例，按 0 或双击恢复 50:50"
                              className={`sn-split-resizer sn-split-resizer-${splitLayout.mode}${splitResizing ? " is-dragging" : ""}`}
                              style={
                                splitLayout.mode === "horizontal"
                                  ? { gridColumn: "2", gridRow: "1 / 3" }
                                  : { gridColumn: "1", gridRow: "3" }
                              }
                              onPointerDown={beginSplitDividerDrag}
                              onPointerMove={moveSplitDividerDrag}
                              onPointerUp={endSplitDividerDrag}
                              onPointerCancel={endSplitDividerDrag}
                              onLostPointerCapture={endSplitDividerDrag}
                              onBlur={endSplitDividerDrag}
                              onDoubleClick={() => {
                                triggerInstantResizeFlag()
                                applyTabMutation(selectedNotebook.id, (cur) =>
                                  setSplitRatio(cur, tablet ? 0.6 : DEFAULT_SPLIT_RATIO, {
                                    minRatio: splitLayout.minRatio,
                                    maxRatio: splitLayout.maxRatio,
                                  }),
                                )
                              }}
                              onKeyDown={handleSplitDividerKeyDown}
                            >
                              <span
                                className="sn-split-resizer-pill"
                                aria-hidden="true"
                              />
                              {splitResizing && (
                                <span
                                  className="sn-split-resizer-readout sn-mono"
                                  aria-hidden="true"
                                >
                                  {Math.round(splitLayout.clampedRatio * 100)}% /{" "}
                                  {100 -
                                    Math.round(splitLayout.clampedRatio * 100)}
                                  %
                                </span>
                              )}
                            </div>
                          </>
                        )}

                      {/* Keep NotesPanel mounted in a stable slot when replaced by feature ephemeral tab so unsaved drafts survive */}
                      {showNotesHost &&
                        (() => {
                          const notesEncoded = encodeDomIdPart("notes")
                          const notesPaneIdx = notesVisibility.paneIndex
                          const notesVisible = isNotesVisible
                          const notesGridStyle: CSSProperties | undefined =
                            !notesVisible
                              ? undefined
                              : !activeSplit
                                ? { gridColumn: "1", gridRow: "1" }
                                : !isDualSplitVisible
                                  ? { gridColumn: "1", gridRow: "2" }
                                  : splitLayout?.mode === "horizontal"
                                    ? {
                                        gridColumn:
                                          notesPaneIdx === 0 ? "1" : "3",
                                        gridRow: "2",
                                      }
                                    : {
                                        gridColumn: "1",
                                        gridRow:
                                          notesPaneIdx === 0 ? "2" : "5",
                                      }
                          const notesNarrow =
                            isDualSplitVisible &&
                            splitLayout &&
                            ((notesPaneIdx === 0 && splitLayout.pane0Narrow) ||
                              (notesPaneIdx === 1 && splitLayout.pane1Narrow))
                          const notesBody = slots?.renderNotes ? (
                            slots.renderNotes({
                              railHost:compactLayout||leftPaneHidden?null:notesRail,
                              phone:fusion==="phone",
                              editing:editingCourse===selectedNotebook.id,
                              onSelected:()=>setActiveNoteIdByNotebook(prev=>{
                                const next={...prev}
                                delete next[selectedNotebook.id]
                                return next
                              }),
                              onEditing:value=>{
                                setEditingCourse(value?selectedNotebook.id:null)
                                if(value&&!isNotesVisible)handleQuickOpenNotes()
                              },
                              notebookId: selectedNotebook.id,
                              selectedNoteId:
                                activeNoteIdByNotebook[selectedNotebook.id] ?? null,
                              onNoteSaved: () => handleNoteSaved(selectedNotebook.id),
                              onDirtyChange: (dirty) => {
                                if (dirty) dirtyNotesNotebook.current = selectedNotebook.id
                                else if (dirtyNotesNotebook.current === selectedNotebook.id) dirtyNotesNotebook.current = null
                              },
                              onOpenSource: (sourceId) =>
                                handleSelectSource(sourceId, { pin: true }),
                            })
                          ) : (
                            <div className="sn-slot-empty">
                              <p>笔记列表与编辑器将在笔记模块接入后显示。</p>
                            </div>
                          )
                          return (
                            <div
                              key={`notes:${selectedNotebook.id}`}
                              id={`${tabsIdPrefix}-panel-${notesEncoded}`}
                              role={hasNotesTab ? "tabpanel" : undefined}
                              aria-labelledby={
                                hasNotesTab
                                  ? `${tabsIdPrefix}-tab-${notesEncoded}`
                                  : undefined
                              }
                              aria-hidden={!notesVisible || undefined}
                              hidden={!notesVisible}
                              inert={!notesVisible || undefined}
                              data-workspace-tab-pane={
                                isDualSplitVisible && notesPaneIdx !== null
                                  ? String(notesPaneIdx)
                                  : undefined
                              }
                              data-pane-active={
                                isDualSplitVisible && notesPaneIdx !== null
                                  ? activeSplit?.activePane === notesPaneIdx
                                    ? "true"
                                    : "false"
                                  : undefined
                              }
                              data-pane-narrow={notesNarrow ? "true" : undefined}
                              style={notesGridStyle}
                              className={`sn-tabpanel sn-center-fade${
                                isDualSplitVisible &&
                                notesPaneIdx !== null &&
                                activeSplit?.activePane === notesPaneIdx
                                  ? " is-split-pane-active"
                                  : ""
                              }`}
                              onPointerDownCapture={() => {
                                if (
                                  activeSplit &&
                                  notesPaneIdx !== null &&
                                  activeSplit.activePane !== notesPaneIdx
                                ) {
                                  handleFocusSplitPane(notesPaneIdx)
                                }
                              }}
                              onFocusCapture={() => {
                                if (
                                  activeSplit &&
                                  notesPaneIdx !== null &&
                                  activeSplit.activePane !== notesPaneIdx
                                ) {
                                  handleFocusSplitPane(notesPaneIdx)
                                }
                              }}
                            >
                              {TabZoomBoundary ? (
                                <TabZoomBoundary
                                  tabId="notes"
                                  enabled={notesVisible && centerInteractive}
                                  command={
                                    activeZoomCommand?.tabId === "notes"
                                      ? activeZoomCommand.command
                                      : undefined
                                  }
                                >
                                  {notesBody}
                                </TabZoomBoundary>
                              ) : (
                                notesBody
                              )}
                            </div>
                          )
                        })()}

                      {orderedNonNotesTabs.map((tab) => {
                        const vis = getTabVisibility(tab.id)
                        const encodedId = encodeDomIdPart(tab.id)
                        const domTabId = `${tabsIdPrefix}-tab-${encodedId}`
                        const domPanelId = `${tabsIdPrefix}-panel-${encodedId}`
                        const gridStyle: CSSProperties | undefined =
                          !vis.isVisible
                            ? undefined
                            : !activeSplit
                              ? { gridColumn: "1", gridRow: "1" }
                              : !isDualSplitVisible
                                ? { gridColumn: "1", gridRow: "2" }
                                : splitLayout?.mode === "horizontal"
                                  ? {
                                      gridColumn:
                                        vis.paneIndex === 0 ? "1" : "3",
                                      gridRow: "2",
                                    }
                                  : {
                                      gridColumn: "1",
                                      gridRow: vis.paneIndex === 0 ? "2" : "5",
                                    }
                        const paneNarrow =
                          isDualSplitVisible &&
                          splitLayout &&
                          ((vis.paneIndex === 0 && splitLayout.pane0Narrow) ||
                            (vis.paneIndex === 1 && splitLayout.pane1Narrow))
                        if (fusion!=="desktop" && !vis.isVisible && tab.kind==="source" &&
                          !dirtySources.current.get(tab.notebookId)?.has(tab.sourceId) && /\.pdf$/i.test(tab.title)) return null
                        const panelContent = (
                          <PaneActive.Provider value={fusion === "desktop" || (vis.isVisible && !mainPaneHidden && !forgePreviewVisible && (expanded === null || vis.paneIndex === expanded))}>
                            {renderCenterTabPanel(tab)}
                          </PaneActive.Provider>
                        )
                        return (
                          <div
                            key={`${tab.notebookId}:${tab.id}`}
                            id={domPanelId}
                            role="tabpanel"
                            aria-labelledby={domTabId}
                            onChangeCapture={event => {
                              const target = event.target as Element
                              if (tab.kind === "studio" && !target.matches("input[type=search]") &&
                                (target.closest(".sn-plan-form") || target.matches("textarea:not(.sn-study-body textarea)")))
                                workFor(tab).draft = Symbol()
                            }}
                            onKeyDownCapture={event => {
                              const target = event.target as Element
                              if (tab.kind === "studio" && (event.key === "Enter" || event.key === " ") &&
                                target.closest(".sn-plan-form [role=combobox][aria-expanded=true]"))
                                workFor(tab).draft = Symbol()
                            }}
                            onClickCapture={event => {
                              const target = event.target as Element
                              if (tab.kind === "studio" && target.closest(".sn-plan-form") &&
                                target.closest("button,[role=option]") &&
                                !target.closest(".sn-plan-submit,[data-edit-sources],[aria-haspopup],[role=combobox],summary"))
                                workFor(tab).draft = Symbol()
                            }}
                            onChange={e=>{if(tab.preview && (tab.kind!=="source" || (e.target as Element).matches("textarea,[contenteditable]")))applyTabMutation(tab.notebookId,s=>promoteEphemeralTab(s,tab.id))}}
                            onClick={e=>{if(tab.preview && tab.kind==="studio" && (e.target as Element).closest("button,input,textarea,select,[role=button]"))applyTabMutation(tab.notebookId,s=>promoteEphemeralTab(s,tab.id))}}
                            aria-hidden={!vis.isVisible || undefined}
                            hidden={!vis.isVisible}
                            inert={!vis.isVisible || undefined}
                            data-workspace-tab-pane={
                              isDualSplitVisible && vis.paneIndex !== null
                                ? String(vis.paneIndex)
                                : undefined
                            }
                            data-pane-active={
                              isDualSplitVisible && vis.paneIndex !== null
                                ? activeSplit?.activePane === vis.paneIndex
                                  ? "true"
                                  : "false"
                                : undefined
                            }
                            data-pane-narrow={paneNarrow ? "true" : undefined}
                            style={gridStyle}
                            className={`sn-tabpanel sn-center-fade${
                              isDualSplitVisible &&
                              vis.paneIndex !== null &&
                              activeSplit?.activePane === vis.paneIndex
                                ? " is-split-pane-active"
                                : ""
                            }`}
                            onPointerDownCapture={() => {
                              if (
                                activeSplit &&
                                vis.paneIndex !== null &&
                                activeSplit.activePane !== vis.paneIndex
                              ) {
                                handleFocusSplitPane(vis.paneIndex)
                              }
                            }}
                            onFocusCapture={() => {
                              if (
                                activeSplit &&
                                vis.paneIndex !== null &&
                                activeSplit.activePane !== vis.paneIndex
                              ) {
                                handleFocusSplitPane(vis.paneIndex)
                              }
                            }}
                          >
                            <WorkContext.Provider value={workFor(tab)}>
                              {TabZoomBoundary ? (
                                <TabZoomBoundary
                                  tabId={tab.id}
                                  enabled={vis.isVisible && centerInteractive}
                                  messagesOnly={tab.kind === "conversation"}
                                  command={
                                    activeZoomCommand?.tabId === tab.id
                                      ? activeZoomCommand.command
                                      : undefined
                                  }
                                >
                                  {panelContent}
                                </TabZoomBoundary>
                              ) : (
                                panelContent
                              )}
                            </WorkContext.Provider>
                          </div>
                        )
                      })}
                    </div>
                  )}
                </div>
              </>
            )}
          </main>

          {/* Right Pane: Forge */}
          <aside
            ref={studioPaneRef}
            id="sn-studio-pane"
            className="sn-pane sn-pane-studio"
            aria-label="Forge"
            aria-hidden={rightPaneHidden || undefined}
            inert={rightPaneHidden || undefined}
          >
            <div className="sn-pane-inner sn-pane-inner-right" data-plan-tools={showPlanTools || undefined}>
              <div className="sn-pane-head">
                <h2 className="sn-pane-title"><Shapes size={17}/> Forge</h2>
                {fusion!=="desktop" && supports("forge") && selectedNotebook && !selectedNotebook.archived && <button className="sn-btn" onClick={()=>setNewForge({course:selectedNotebook.id,ids:[]})}>＋ 新建</button>}
                <button type="button" className="sn-btn sn-btn-ghost sn-btn-sm sn-plan-switch"
                  onClick={() => {
                    setShowPlanTools(v => !v)
                    planHost?.parentElement?.scrollTo(0, 0)
                  }}>{showPlanTools ? "返回预览" : "工具与成果"}</button>
                <button
                  ref={collapseRightBtnRef}
                  type="button"
                  className="sn-icon-btn sn-pane-collapse-btn"
                  aria-label="折叠 Forge 栏"
                  aria-controls="sn-studio-pane"
                  aria-expanded={!prefs.rightCollapsed}
                  title="折叠 Forge 栏"
                  onClick={() => handleCollapseSidePane("right")}
                >
                  <IconPanelRight size={15} />
                </button>
              </div>
              <div className="sn-pane-scroll">
                <div ref={setPlanHost} className="sn-plan-host"/>
                <div className="sn-studio-library">{renderStudioBody()}</div>
              </div>
            </div>
          </aside>
        </div>

        {/* Narrow / Compact Screen Bottom Navigation */}
        {sideOutline && <ChatSheet className="fusion-create fusion-outline-list" dismiss={()=>setSideOutline(null)} aria-label="左侧目录">
          <h3>{pane0Tab?.title}</h3>
          {directory && pane0Tab?.kind==="studio" && pane0Tab.studioTargetId===directory.book &&
            directory.chapters.map(chapter=><button key={chapter.id} onClick={()=>{
              setChapterJump({course:directory.course,book:directory.book,chapter:chapter.id})
              setExpanded(null)
              setSideOutline(null)
            }}>{chapter.title}</button>)}
          {!sideOutline.length && !(directory && pane0Tab?.kind==="studio" && pane0Tab.studioTargetId===directory.book) && <p>当前内容没有可定位的标题或页码。</p>}
          {sideOutline.map((el,index)=><button type="button" key={index} onClick={()=>{
            setExpanded(null)
            setSideOutline(null)
            requestAnimationFrame(()=>el.scrollIntoView({block:"start"}))
          }}>{el.dataset.pdfPage ? "第 "+el.dataset.pdfPage+" 页" : el.textContent}</button>)}
          <button onClick={()=>setSideOutline(null)}>关闭</button>
        </ChatSheet>}
        {citationSheet && citationSheet.course===selectedNotebook?.id &&
          <ChatSheet className="fusion-create fusion-citation" aria-label="引用原文" dismiss={()=>setCitationSheet(undefined)}>
            <header><h3>来源引用</h3><button aria-label="关闭引用" onClick={()=>setCitationSheet(undefined)}>×</button></header>
            <strong>{citationSheet.snapshot.filename}</strong>
            <blockquote>{citationSheet.snapshot.excerpt}</blockquote>
            <footer>
              <button type="button" onClick={()=>{
                const {course,snapshot,terms,tabId}=citationSheet
                setCitationSheet(undefined)
                setReturnToThread({course,source:snapshot.source_id,tabId})
                handleOpenCitation(course,snapshot,terms)
              }}>定位原件</button>
              <button type="button" onClick={()=>setCitationSheet(undefined)}>返回对话</button>
            </footer>
          </ChatSheet>}
        {newForge && newForge.course===selectedNotebook?.id && <ChatSheet className="fusion-create" dismiss={()=>setNewForge(undefined)} aria-label="新建 Forge">
          <header><h3>新建成果</h3><span className={newForge.ids.length?"":"sn-sr-only"}>{newForge.ids.length} 份资料</span>
            <button type="button" aria-label="取消" onClick={()=>setNewForge(undefined)}>×</button>
          </header>
          <div>{studioItems.filter(item=>mobileOrder.includes(item.id)).sort((a,b)=>mobileOrder.indexOf(a.id)-mobileOrder.indexOf(b.id)).map(item=>
            <button type="button" key={item.id} onClick={()=>{
              setSeedByTool(prev=>({...prev,[item.id]:newForge}))
              handleOpenStudioItem(item,{preferCreate:true})
              setNewForge(undefined)
            }}><StudioKindIcon kind={item.iconKind} size={21}/><span>{COMPACT_TILE_LABELS[item.id]}</span></button>)}</div>

        </ChatSheet>}
        {fusion!=="desktop" && audioPlayer?.isConnected && !audioPlayer.paused &&
          (mobilePane!=="main" || activeStudioItemId!=="audio") &&
          <button className="fusion-mini" onClick={()=>{audioPlayer.pause();setAudioPlayer(undefined)}}>Ⅱ 暂停音频</button>}
        {(() => {
          const activeMobileNav = activeFusionNav({
            mobilePane,
            leftRailTab:leftRailTab==="notes"?"sources":leftRailTab,
            activeTabKind: activeTab?.kind,
            forgePreviewVisible,
            dualSplitHasConversation:
              isDualSplitVisible &&
              (pane0Tab?.kind === "conversation" || pane1Tab?.kind === "conversation"),
          })
          return (
        <nav className="sn-mobile-nav" aria-label="主导航">
          {tablet && <a href="/" className="sn-brand fusion-rail-brand" aria-label="课程首页" onClick={e=>{e.preventDefault();handleOpenStartTab()}}><span className="sn-brand-mark"/></a>}
          <button
            type="button"
            className={`sn-mobile-nav-btn ${
              activeMobileNav === "sources" ? "is-active" : ""
            }`}
            aria-current={activeMobileNav === "sources" ? "page" : undefined}
            onClick={() => {setForgePreview(undefined);setLeftRailTab("sources");setMobilePane("sources")}}
          >
            <FusionBooks size={18} />
            <span>来源</span>
          </button>
          <button
            type="button"
            className={`sn-mobile-nav-btn ${
              activeMobileNav === "main" ? "is-active" : ""
            }`}
            aria-current={activeMobileNav === "main" ? "page" : undefined}
            onClick={() => {setForgePreview(undefined);if(activeConversationId || !selectedNotebook)setMobilePane("main");else void handleQuickOpenConversations()}}
          >
            <MessageCircle size={18} />
            <span>对话</span>
          </button>
          <button
            type="button"
            className={`sn-mobile-nav-btn ${
              activeMobileNav === "studio" ? "is-active" : ""
            }`}
            aria-current={activeMobileNav === "studio" ? "page" : undefined}
            onClick={() => {setForgePreview(undefined);setMobilePane("studio")}}
          >
            <FusionStar size={20} />
            <span>Forge</span>
          </button>
        {tablet && <>
            <TabletTools items={studioItems} notes={handleQuickOpenNotes} enabled={supports("forge")} open={handleOpenStudioItem}/>
            <button onClick={()=>document.querySelector<HTMLButtonElement>(".sn-course-find")?.click()}><Search/>搜索</button>
            <button onClick={()=>openSettingsDrawer()}><Settings/>设置</button>
          </>}
        </nav>
          )
        })()}

        {/* Viewport-Fixed Tab Context / Action Menu (not clipped by tabbar overflow) */}
        {tabMenu &&
          selectedNotebook &&
          (() => {
            const menuTab = currentNotebookTabs.tabs.find(
              (t) => t.id === tabMenu.tabId,
            )
            if (!menuTab) return null
            const menuTabIndex = currentNotebookTabs.tabs.findIndex(
              (t) => t.id === tabMenu.tabId,
            )
            const splitPaneOfMenuTab: 0 | 1 | null = activeSplit
              ? activeSplit.paneTabIds[0] === menuTab.id
                ? 0
                : activeSplit.paneTabIds[1] === menuTab.id
                  ? 1
                  : null
              : null
            const firstPaneLabel = `${splitPositionLabels[0]}侧`
            const secondPaneLabel = `${splitPositionLabels[1]}侧`
            return (
              <div
                ref={tabMenuRef}
                className="sn-tab-menu sn-view-fade"
                role="menu"
                aria-label={`${tabMenu.tabTitle} 标签操作`}
                style={{
                  left: `${tabMenu.left}px`,
                  top: `${tabMenu.top}px`,
                }}
                onKeyDown={(e) => handleMenuListKeyDown(e, tabMenuRef.current)}
              >
                {!tabMenu.pinned && (
                  <button
                    ref={tabMenuFirstItemRef}
                    type="button"
                    role="menuitem"
                    className="sn-tab-menu-item"
                    onClick={() => {
                      const targetId = tabMenu.tabId
                      const trigger = tabMenu.triggerEl
                      setTabMenu(null)
                      handlePinCenterTab(targetId)
                      window.requestAnimationFrame(() => trigger?.focus())
                    }}
                  >
                    <IconPin size={14} />
                    <span>固定标签</span>
                  </button>
                )}
                {menuTab.kind === "conversation" && (
                  <button
                    type="button"
                    role="menuitem"
                    className="sn-tab-menu-item"
                    onClick={() => {
                      const convId = menuTab.conversationId
                      const currentTitle =
                        conversationsByNotebook[selectedNotebook.id]?.[convId]?.title ??
                        menuTab.title
                      setTabMenu(null)
                      setRenameConvModal({
                        notebookId: selectedNotebook.id,
                        conversationId: convId,
                        initialTitle: currentTitle,
                      })
                      setRenameConvDraft(currentTitle)
                      setRenameConvError(null)
                    }}
                  >
                    <IconEdit size={14} />
                    <span>重命名会话</span>
                  </button>
                )}
                <button
                  ref={tabMenu.pinned ? tabMenuFirstItemRef : undefined}
                  type="button"
                  role="menuitem"
                  className="sn-tab-menu-item"
                  disabled={menuTabIndex <= 0}
                  onClick={() => {
                    const targetId = tabMenu.tabId
                    const trigger = tabMenu.triggerEl
                    setTabMenu(null)
                    applyTabMutation(selectedNotebook.id, (cur) =>
                      moveTabByDirection(cur, targetId, "left"),
                    )
                    window.requestAnimationFrame(() => trigger?.focus())
                  }}
                >
                  <IconArrowLeft size={14} />
                  <span>左移</span>
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="sn-tab-menu-item"
                  disabled={
                    menuTabIndex === -1 ||
                    menuTabIndex >= currentNotebookTabs.tabs.length - 1
                  }
                  onClick={() => {
                    const targetId = tabMenu.tabId
                    const trigger = tabMenu.triggerEl
                    setTabMenu(null)
                    applyTabMutation(selectedNotebook.id, (cur) =>
                      moveTabByDirection(cur, targetId, "right"),
                    )
                    window.requestAnimationFrame(() => trigger?.focus())
                  }}
                >
                  <IconArrowRight size={14} />
                  <span>右移</span>
                </button>

                {splitEnabled && <div className="sn-tab-menu-sep" role="separator" />}

                {!splitEnabled ? null : !activeSplit ? (
                  <>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() =>
                        openEnterSplitPicker(
                          menuTab,
                          "horizontal",
                          tabMenu.triggerEl,
                        )
                      }
                    >
                      <IconSplitHorizontal size={14} />
                      <span>左右分屏</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() =>
                        openEnterSplitPicker(
                          menuTab,
                          "vertical",
                          tabMenu.triggerEl,
                        )
                      }
                    >
                      <IconSplitVertical size={14} />
                      <span>上下分屏</span>
                    </button>
                  </>
                ) : splitPaneOfMenuTab !== null ? (
                  <>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() =>
                        openReplacePanePicker(
                          splitPaneOfMenuTab,
                          tabMenu.triggerEl,
                        )
                      }
                    >
                      <IconReplacePane size={14} />
                      <span>替换窗格内容</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        handleSwapSplitPanes()
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      <IconSwapPanes size={14} />
                      <span>互换窗格</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        handleToggleSplitDirection()
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      {activeSplit.direction === "horizontal" ? (
                        <IconSplitVertical size={14} />
                      ) : (
                        <IconSplitHorizontal size={14} />
                      )}
                      <span>
                        {activeSplit.direction === "horizontal"
                          ? "切换为上下分屏"
                          : "切换为左右分屏"}
                      </span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        setTabMenu(null)
                        handleExitSplitMode()
                      }}
                    >
                      <IconExitSplit size={14} />
                      <span>退出分屏</span>
                    </button>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const targetId = menuTab.id
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        applyTabMutation(selectedNotebook.id, (cur) =>
                          replaceSplitPaneTab(cur, 0, targetId),
                        )
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      <IconReplacePane size={14} />
                      <span>在{firstPaneLabel}打开</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const targetId = menuTab.id
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        applyTabMutation(selectedNotebook.id, (cur) =>
                          replaceSplitPaneTab(cur, 1, targetId),
                        )
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      <IconReplacePane size={14} />
                      <span>在{secondPaneLabel}打开</span>
                    </button>
                  </>
                )}

                {TabZoomBoundary && (
                  <>
                    <div className="sn-tab-menu-sep" role="separator" />
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const targetId = menuTab.id
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        dispatchTabZoomCommand(targetId, "in")
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      <IconZoomIn size={14} />
                      <span>放大</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const targetId = menuTab.id
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        dispatchTabZoomCommand(targetId, "out")
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      <IconZoomOut size={14} />
                      <span>缩小</span>
                    </button>
                    <button
                      type="button"
                      role="menuitem"
                      className="sn-tab-menu-item"
                      onClick={() => {
                        const targetId = menuTab.id
                        const trigger = tabMenu.triggerEl
                        setTabMenu(null)
                        dispatchTabZoomCommand(targetId, "reset")
                        window.requestAnimationFrame(() => trigger?.focus())
                      }}
                    >
                      <IconRefresh size={14} />
                      <span>重置缩放</span>
                    </button>
                  </>
                )}

                <div className="sn-tab-menu-sep" role="separator" />

                <button
                  type="button"
                  role="menuitem"
                  className="sn-tab-menu-item"
                  onClick={() => {
                    const targetId = tabMenu.tabId
                    setTabMenu(null)
                    handleCloseCenterTab(targetId)
                  }}
                >
                  <IconClose size={14} />
                  <span>关闭标签</span>
                </button>
              </div>
            )
          })()}

        {/* Split Pane Actions Menu */}
        {paneMenu && activeSplit && (
          <div
            ref={paneMenuRef}
            className="sn-tab-menu sn-view-fade"
            role="menu"
            aria-label={`${paneMenu.tabTitle} 窗格操作`}
            style={{
              left: `${paneMenu.left}px`,
              top: `${paneMenu.top}px`,
            }}
            onKeyDown={(e) => handleMenuListKeyDown(e, paneMenuRef.current)}
          >
            <button
              ref={paneMenuFirstItemRef}
              type="button"
              role="menuitem"
              className="sn-tab-menu-item"
              onClick={() =>
                openReplacePanePicker(paneMenu.paneIndex, paneMenu.triggerEl)
              }
            >
              <IconReplacePane size={14} />
              <span>替换内容…</span>
            </button>
            <button
              type="button"
              role="menuitem"
              className="sn-tab-menu-item"
              onClick={() => {
                const trigger = paneMenu.triggerEl
                setPaneMenu(null)
                handleSwapSplitPanes()
                window.requestAnimationFrame(() => trigger?.focus())
              }}
            >
              <IconSwapPanes size={14} />
              <span>互换窗格</span>
            </button>
            <button
              type="button"
              role="menuitem"
              className="sn-tab-menu-item"
              onClick={() => {
                const trigger = paneMenu.triggerEl
                setPaneMenu(null)
                handleToggleSplitDirection()
                window.requestAnimationFrame(() => trigger?.focus())
              }}
            >
              {activeSplit.direction === "horizontal" ? (
                <IconSplitVertical size={14} />
              ) : (
                <IconSplitHorizontal size={14} />
              )}
              <span>
                {activeSplit.direction === "horizontal"
                  ? "切换为上下分屏"
                  : "切换为左右分屏"}
              </span>
            </button>
            <button
              type="button"
              role="menuitem"
              className="sn-tab-menu-item"
              onClick={() => {
                setPaneMenu(null)
                handleExitSplitMode()
              }}
            >
              <IconExitSplit size={14} />
              <span>退出分屏</span>
            </button>
            <div className="sn-tab-menu-sep" role="separator" />
            <button
              type="button"
              role="menuitem"
              className="sn-tab-menu-item"
              onClick={() => {
                const targetId = paneMenu.tabId
                setPaneMenu(null)
                handleCloseCenterTab(targetId)
              }}
            >
              <IconClose size={14} />
              <span>关闭此标签</span>
            </button>
          </div>
        )}

        {/* Course-Scoped Split Content Picker */}
        {splitEnabled &&
          splitPicker &&
          selectedNotebook &&
          !selectedNotebook.archived &&
          splitPicker.notebookId === selectedNotebook.id && (
            <SplitContentPicker
              notebookId={selectedNotebook.id}
              mode={splitPicker.mode}
              direction={splitPicker.direction}
              anchorTabTitle={splitPicker.anchorTabTitle}
              excludedTabId={splitPicker.excludedTabId}
              otherPaneTabId={splitPicker.otherPaneTabId}
              openTabs={currentNotebookTabs.tabs}
              studioItems={studioItems}
              onSelect={handleSplitPickerSelect}
              onCancel={() => {
                const trigger = splitPicker.triggerEl
                setSplitPicker(null)
                window.requestAnimationFrame(() => trigger?.focus())
              }}
            />
          )}

        {TabDragLayer && (
          <TabDragLayer
            rootRef={workspaceRef}
            notebookId={isActiveCourseSelected ? selectedNotebook.id : null}
            enabled={centerInteractive && currentNotebookTabs.tabs.length > 0}
            splitEnabled={splitEnabled}
            onDrop={handleTabInteractionDrop}
          />
        )}

        {/* Workspace Settings Drawer: Two Real Extensible Sections (外观 / 存储) */}
        {guideStep !== null && !settingsOpen && (
          <WelcomeGuide step={guideStep} setStep={setGuideStep}
            course={isActiveCourseSelected ? selectedNotebook?.title ?? null : null}
            configure={target => {
              setGuideTarget(target)
              setSettingsQuery("")
              selectSection(target === "api" || target === "slots" || target === "search" || target === "agents" ? "providers" : target)
              setSettingsOpen(true)
            }}
            finish={action => {
              setGuideStep(null)
              setFirstLaunch(false)
              if (action === "create") openCreateCourse()
              if (action === "import" && isActiveCourseSelected) {
                setFocusMode(false)
                setLeftRailTab("sources")
                if (compactLayout) setMobilePane("sources")
                else if (prefs.leftCollapsed) handleExpandSidePane("left")
                requestAnimationFrame(() => sourcesPaneRef.current?.querySelector<HTMLInputElement>(".sn-sources-file-input")?.click())
              }
            }}
          />
        )}
        {settingsPresence.mounted && (
          <div
            className="sn-backdrop sn-overlay-backdrop"
            data-state={settingsPresence.state}
            aria-hidden={!settingsOpen || undefined}
            inert={!settingsOpen || undefined}
            onClick={(e) => {
              if (e.target === e.currentTarget) closeSettingsDrawer()
            }}
          >
            <div
              className="sn-drawer sn-overlay-drawer sn-settings-center"
              data-state={settingsPresence.state}
              data-list={sectionList}
              role="dialog" aria-modal="true" aria-labelledby={settingsDialogTitleId}
            >
              <header className="sn-preference-head">
                <h2 id={settingsDialogTitleId}>设置</h2>
                <button className="sn-icon-btn sn-settings-back" aria-label="返回设置列表" onClick={() => setSectionList(true)}><ArrowLeft size={18}/></button>
                <h3>{activeSettingsSection.label}</h3>
                <button ref={settingsCloseBtnRef} type="button" className="sn-icon-btn" aria-label="关闭设置" onClick={closeSettingsDrawer}>
                  <IconClose size={15}/>
                </button>
              </header>
              <nav className="sn-settings-nav">
                <label><Search size={15}/><input type="search" placeholder="搜索设置" aria-label="搜索设置"
                  value={settingsQuery} onChange={e => setSettingsQuery(e.target.value)}
                  onKeyDown={e => {
                    if (e.key === "Enter" && !e.nativeEvent.isComposing && filteredSections.length) selectSection(filteredSections[0].id)
                  }}/></label>
                <div className="sn-settings-tabs" role="tablist" aria-orientation="vertical" aria-label="设置分区">
                  {filteredSections.map((section, idx) => {
                    const selected = section.id === settingsSection
                    return <div key={section.id}>
                      {filteredSections[idx-1]?.group !== section.group && <small>{section.group}</small>}
                      <button type="button" role="tab" aria-selected={selected}
                        id={settingsIdPrefix + "-tab-" + section.id}
                        aria-label={section.name} title={section.label}
                        className="sn-settings-nav-btn" onClick={() => selectSection(section.id)}
                        onKeyDown={e => handleSettingsTabKeyDown(e, idx)}>
                        <section.icon size={16}/>{section.label}
                      </button>
                    </div>
                  })}
                </div>
                {!filteredSections.length && <p role="status">没有匹配的设置</p>}
              </nav>
              <div className="sn-dialog-body sn-settings-body" key={activeSettingsSection.id}>
                <div role="tabpanel" aria-label={activeSettingsSection.label} className="sn-settings-panel">
                  <Suspense fallback={<p className="sn-empty-inline" role="status">正在加载设置…</p>}>
                    {activeSettingsSection.render()}
                  </Suspense>
                </div>
              </div>
              <footer className="sn-save-status">
                {settingsSection === "code" ? <CodePaletteFooter/> :
                  preferenceStatus === "error" ? <span role="alert">偏好未同步到工作区。
                    <button className="sn-btn sn-btn-ghost" onClick={() => reloadPreferences()}>重试</button></span> :
                  preferenceStatus === "local-error" ? <span role="alert">浏览器无法保存本机偏好，请检查存储权限。</span> :
                  settingsSection === "appearance" ? <span role="status">{{
                    local: "外观偏好保存在本机浏览器", loading: "正在读取工作区偏好…",
                    saving: "正在保存偏好…", saved: "偏好已保存到当前工作区",
                  }[preferenceStatus]}</span> :
                  settingsSection === "course" ? selectedNotebook?.title :
                  settingsSection === "help" ? buildLabel : "ExamNotebook v"+version}
                {guideStep !== null && <button className="sn-btn sn-btn-primary" onClick={closeSettingsDrawer}>返回向导</button>}
              </footer>
            </div>
          </div>
        )}

        {/* Create / Edit Course Modal */}
        {courseFormPresence.mounted && activeCourseFormView && (
          <div
            className="sn-backdrop sn-overlay-backdrop"
            data-state={courseFormPresence.state}
            aria-hidden={!courseForm || undefined}
            inert={!courseForm || undefined}
            onClick={(e) => {
              if (e.target === e.currentTarget && !formBusy) {
                closeCourseModal()
              }
            }}
          >
            <div
              className="sn-modal sn-overlay-modal"
              data-state={courseFormPresence.state}
              role="dialog"
              aria-modal="true"
              aria-labelledby={courseDialogTitleId}
            >
              <div className="sn-dialog-head">
                <h2 id={courseDialogTitleId}>
                  {activeCourseFormView.mode === "create"
                    ? "新建课程"
                    : "编辑课程"}
                </h2>
                <button
                  type="button"
                  className="sn-icon-btn"
                  aria-label="关闭对话框"
                  disabled={formBusy}
                  onClick={closeCourseModal}
                >
                  <IconClose size={15} />
                </button>
              </div>

              <form
                className="sn-dialog-body sn-form"
                onSubmit={(e) => void handleSubmitCourse(e)}
                noValidate
              >
                <div className="sn-field">
                  <label htmlFor={courseTitleInputId} className="sn-label">
                    课程名称 <span aria-hidden="true">*</span>
                  </label>
                  <input
                    ref={titleInputRef}
                    id={courseTitleInputId}
                    type="text"
                    className="sn-input"
                    value={formTitle}
                    maxLength={MAX_TITLE_LENGTH}
                    disabled={formBusy}
                    placeholder="例如 西方经济学"
                    onChange={(e) => {
                      setFormTitle(e.target.value)
                      setFormError(null)
                    }}
                  />
                </div>

                <div className="sn-field">
                  <label htmlFor={courseDescInputId} className="sn-label">
                    课程简介
                  </label>
                  <textarea
                    id={courseDescInputId}
                    className="sn-textarea"
                    rows={3}
                    value={formDescription}
                    maxLength={MAX_DESCRIPTION_LENGTH}
                    disabled={formBusy}
                    placeholder="可选，记录学期、教材或学习范围"
                    onChange={(e) => {
                      setFormDescription(e.target.value)
                      setFormError(null)
                    }}
                  />
                </div>

                {formError && (
                  <p className="sn-form-error" role="alert">
                    {formError}
                  </p>
                )}

                <div className="sn-dialog-actions">
                  <button
                    type="button"
                    className="sn-btn sn-btn-secondary"
                    disabled={formBusy}
                    onClick={closeCourseModal}
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    className="sn-btn sn-btn-primary"
                    disabled={formBusy || !formTitle.trim()}
                  >
                    {formBusy
                      ? activeCourseFormView.mode === "create"
                        ? "正在创建…"
                        : "正在保存…"
                      : activeCourseFormView.mode === "create"
                        ? "创建课程"
                        : "保存修改"}
                  </button>
                </div>
              </form>
            </div>
          </div>
        )}

        {/* Rename Conversation Modal (from Tab Context Menu) */}
        {renameConvModal && (
          <div
            className="sn-backdrop sn-overlay-backdrop"
            data-state="open"
            onClick={(e) => {
              if (e.target === e.currentTarget && !renameConvBusy) {
                setRenameConvModal(null)
              }
            }}
          >
            <div
              className="sn-modal sn-modal-sm sn-overlay-modal"
              data-state="open"
              role="dialog"
              aria-modal="true"
              aria-label="重命名会话"
            >
              <div className="sn-dialog-head">
                <h2>重命名会话</h2>
                <button
                  type="button"
                  className="sn-icon-btn"
                  aria-label="关闭重命名窗口"
                  disabled={renameConvBusy}
                  onClick={() => setRenameConvModal(null)}
                >
                  <IconClose size={15} />
                </button>
              </div>
              <form
                className="sn-dialog-body sn-form"
                onSubmit={(e) => void handleConfirmRenameConversation(e)}
              >
                <label className="sn-field">
                  <span className="sn-field-label">会话名称</span>
                  <input
                    type="text"
                    className="sn-input"
                    maxLength={MAX_TITLE_LENGTH}
                    autoFocus
                    disabled={renameConvBusy}
                    value={renameConvDraft}
                    onChange={(e) => {
                      setRenameConvDraft(e.target.value)
                      if (renameConvError) setRenameConvError(null)
                    }}
                  />
                </label>
                {renameConvError && (
                  <p className="sn-form-error" role="alert">
                    {renameConvError}
                  </p>
                )}
                <div className="sn-dialog-actions">
                  <button
                    type="button"
                    className="sn-btn sn-btn-secondary"
                    disabled={renameConvBusy}
                    onClick={() => setRenameConvModal(null)}
                  >
                    取消
                  </button>
                  <button
                    type="submit"
                    className="sn-btn sn-btn-primary"
                    disabled={renameConvBusy || !renameConvDraft.trim()}
                  >
                    {renameConvBusy ? "正在保存…" : "保存"}
                  </button>
                </div>
              </form>
            </div>
          </div>
        )}

        {/* Archive Confirmation Modal */}
        {archivePresence.mounted && activeArchiveView && (
          <div
            className="sn-backdrop sn-overlay-backdrop"
            data-state={archivePresence.state}
            aria-hidden={!archiveTarget || undefined}
            inert={!archiveTarget || undefined}
            onClick={(e) => {
              if (e.target === e.currentTarget && !archiveBusy) {
                closeArchiveModal()
              }
            }}
          >
            <div
              className="sn-modal sn-modal-sm sn-overlay-modal"
              data-state={archivePresence.state}
              role="alertdialog"
              aria-modal="true"
              aria-labelledby={archiveDialogTitleId}
            >
              <div className="sn-dialog-head">
                <h2 id={archiveDialogTitleId}>归档课程</h2>
                <button
                  type="button"
                  className="sn-icon-btn"
                  aria-label="关闭确认框"
                  disabled={archiveBusy}
                  onClick={closeArchiveModal}
                >
                  <IconClose size={15} />
                </button>
              </div>
              <div className="sn-dialog-body sn-form">
                <p className="sn-confirm-text">
                  确定归档「{activeArchiveView.title}
                  」？归档后课程移入已归档列表，来源、笔记与会话均保留，随时可恢复。
                </p>
                {archiveError && (
                  <p className="sn-form-error" role="alert">
                    {archiveError}
                  </p>
                )}
                <div className="sn-dialog-actions">
                  <button
                    type="button"
                    className="sn-btn sn-btn-secondary"
                    disabled={archiveBusy}
                    onClick={closeArchiveModal}
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    className="sn-btn sn-btn-warn"
                    disabled={archiveBusy}
                    onClick={() => void handleConfirmArchive()}
                  >
                    {archiveBusy ? "正在归档…" : "确认归档"}
                  </button>
                </div>
              </div>
            </div>
          </div>
        )}
        {forgeToasts.length > 0 && (
          <div className="sn-forge-toast-stack" aria-live="polite">
            {forgeToasts.map((toast) => (
              <div
                key={toast.id}
                className={`sn-forge-toast${toast.state === "failed" ? " is-failed" : " is-success"}`}
                role="status"
                data-testid="forge-completion-toast"
              >
                <div className="sn-forge-toast-body">
                  <div className="sn-forge-toast-title">
                    {toast.state === "failed"
                      ? `「${toast.title}」${toast.kind.endsWith("_refine") ? "微调失败" : "生成失败"}`
                      : `「${toast.result_title ?? toast.title}」${
                          toast.kind.endsWith("_refine")
                            ? "已微调完成"
                            : toast.kind === "study_book_compile_all" || toast.kind === "study_book_compile_chapter"
                              ? "已编排完成"
                              : "已制作完成"
                        }`}
                  </div>
                  <div className="sn-forge-toast-sub">
                    {toast.state === "failed"
                      ? (toast.error_message ?? "请检查 AI 模型配置或稍后重试。")
                      : (toast.model_label
                          ? `由 ${toast.model_label} 生成，已收入右侧内容区`
                          : "已收入右侧内容区，随时可查看")}
                  </div>
                </div>
                <div className="sn-forge-toast-actions">
                  {toast.state === "completed" && toast.result_kind && (
                    <button
                      type="button"
                      className="sn-forge-toast-open"
                      onClick={() => {
                        setForgeToasts((prev) => prev.filter((t) => t.id !== toast.id))
                        openForgeResultTarget(
                          toast.result_kind!,
                          toast.result_id,
                          toast.notebook_id,
                        )
                      }}
                    >
                      立即查看
                    </button>
                  )}
                  <button
                    type="button"
                    className="sn-forge-toast-close"
                    aria-label="关闭提醒"
                    onClick={() =>
                      setForgeToasts((prev) => prev.filter((t) => t.id !== toast.id))
                    }
                  >
                    <IconClose size={14} />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
        {obsidianMountOpen && selectedNotebook && !selectedNotebook.archived && (
          <ObsidianMountDialog
            key={selectedNotebook.id}
            notebookId={selectedNotebook.id}
            notebookTitle={selectedNotebook.title}
            onClose={() => setObsidianMountOpen(false)}
            onOpenObsidianSettings={() => {
              setSectionList(false); setSettingsSection("obsidian")
              setSettingsOpen(true)
            }}
          />
        )}
        {obsidianSyncOpen && selectedNotebook && !selectedNotebook.archived && (
          <ObsidianSyncDialog
            key={selectedNotebook.id}
            notebookId={selectedNotebook.id}
            notebookTitle={selectedNotebook.title}
            onClose={() => setObsidianSyncOpen(false)}
            onOpenObsidianSettings={() => {
              setSectionList(false); setSettingsSection("obsidian")
              setSettingsOpen(true)
            }}
          />
        )}
        {uiScaleHudPercent !== null && (
          <div
            className="sn-ui-scale-hud"
            role="status"
            aria-live="polite"
            aria-atomic="true"
            data-testid="ui-scale-hud"
            data-visible={uiScaleHudVisible ? "true" : "false"}
          >
            <span className="sn-ui-scale-hud-dot" aria-hidden="true" />
            <span className="sn-ui-scale-hud-label">界面缩放</span>
            <span className="sn-ui-scale-hud-value sn-mono">{uiScaleHudPercent}%</span>
          </div>
        )}
      </div>
      </CodePaletteProvider>
      </PdfFlowPrefContext.Provider>
      </TouchWorkspace.Provider>
    </WorkspaceScaleProvider>
    </GradingContext.Provider>
    </ConversationSync.Provider>
  )
}
