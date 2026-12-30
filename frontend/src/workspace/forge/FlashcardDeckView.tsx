import { CustomOptions } from "./CustomOptions"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { SettingSwitch } from "../components"
import { LayoutTemplate } from "lucide-react"
import { HotPreview } from "../HotPreview"
import {ReaderSlot} from "../ReaderBar"
import {
  cancelSpringTransitionCleanup,
  hasActiveTextSelection,
  prefersReducedMotion,
  scheduleSpringTransitionCleanup,
  SWIPE_SPRING_TRANSITION,
  useSwipePager,
} from "../useSwipePager"
import { OfflinePack } from "../OfflinePack"
import { useConnection } from "../useConnection"
import { account, gateway, remote, storage } from "../../cloud/client"
import { readerSession } from "../readerSession"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react"
import {
  Brain, CheckCircle2, FlipHorizontal,
  Check,
  ChevronLeft,
  ChevronRight,
  Circle,
  Layers,
  MessageSquare,
  Plus,
  RotateCw,
  Sparkles,
  Trash2,
  X,
} from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { SafeMarkdownContent } from "../markdown"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import { ForgeHandoffBanner, type ForgeLaunchIntent } from "./forgeLaunchIntent"
import { useForgeSelection } from "./ForgeSelection"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { NotchSlider, TagPicker } from "../motion"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { ForgeBatchModal } from "./ForgeBatchModal"
import { PublishForgeSourceButton } from "./PublishForgeSourceButton"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { NumberStepper } from "./NumberStepper"
import { stripInlineCitationNoise } from "./forgeTextFormat"
import { SourceChip, useForgeShowSources } from "./SourceChip"
import { StudyHint } from "./StudyHint"
import { useForgeContentZoom } from "./useForgeContentZoom"
import {
  createFlashcard,
  deleteFlashcard,
  fetchFlashcardDeck,
  FLASHCARD_FOCUS_OPTIONS,
  FORGE_DIFFICULTY_OPTIONS,
  generateFlashcards,
  reviewFlashcard,
  updateFlashcardPlan,
  syncQueuedReview,
  updateFlashcard,
  type FlashcardCountMode,
  type FlashcardDeck,
  type FlashcardItem,
  type FlashcardType,
  type ForgeJobKind,
  type ForgeModelSelection,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import { PassageSelectionBar } from "../selection"
import "./forge.css"

const flashcardDeckMemoryCache = new Map<string, FlashcardDeck>()

// Support nested LaTeX braces inside cloze slots such as {{c1::$\frac{MU_X}{P_X} = \frac{MU_Y}{P_Y}$}}
const CLOZE_RE = /\{\{c\d+::((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})+)\}\}/g

function ClozeMarkdownContent({
  text,
  revealed,
}: {
  text: string
  revealed: boolean
}) {
  const cleanText = stripInlineCitationNoise(text)
  const parts: Array<{ kind: "text" | "cloze"; value: string }> = []
  let lastIndex = 0
  CLOZE_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = CLOZE_RE.exec(cleanText)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ kind: "text", value: cleanText.slice(lastIndex, match.index) })
    }
    parts.push({ kind: "cloze", value: match[1] ?? "" })
    lastIndex = match.index + match[0].length
  }
  if (lastIndex < cleanText.length) {
    parts.push({ kind: "text", value: cleanText.slice(lastIndex) })
  }
  if (parts.length === 0 || parts.every((p) => p.kind === "text")) {
    return <SafeMarkdownContent content={cleanText} />
  }
  return (
    <div className="sn-cloze-flow">
      {parts.map((part, idx) =>
        part.kind === "text" ? (
          <span key={idx} className="sn-forge-inline-md">
            <SafeMarkdownContent content={part.value} />
          </span>
        ) : (
          <span
            key={idx}
            className={`sn-cloze-slot${revealed ? " is-revealed" : " is-hidden"}`}
          >
            {revealed ? (
              <span className="sn-forge-inline-md">
                <SafeMarkdownContent content={part.value} />
              </span>
            ) : (
              <span>______</span>
            )}
          </span>
        ),
      )}
    </div>
  )
}

function buildFlashcardAskPrompt(card: FlashcardItem): string {
  const frontClean = stripInlineCitationNoise(card.front).replace(CLOZE_RE, "$1")
  const backClean = stripInlineCitationNoise(card.back)
  return `请结合本课资料，帮我深入讲解这张闪卡背后的核心原理、适用条件并举 1 个易错对比：\n正面问题：${frontClean}\n背面解析：${backClean}`
}

export interface FlashcardDeckViewProps {
  notebookId: string
  notebookTitle: string
  defaultDifficulty?: ForgeDifficulty
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusNonce?: number
  onForgeDataChanged?: () => void
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
  onOpenSource?: (sourceId: string) => void
  onAskTutor?: (prompt: string) => void
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

const RATINGS = [
  { rating: 1, label: "没印象", Icon: X, state: "wrong" },
  { rating: 2, label: "不熟悉", Icon: Circle, state: "again" },
  { rating: 3, label: "完全掌握", Icon: Check, state: "correct" },
] as const

type ReviewRound = { practice: boolean; ids: string[]; ratings: Record<string, number> }

// storage() already scopes remote keys by server and username. A restored
// snapshot can have the very same course, card and revision under that name.
// Use the stable workspace ID, never the transient reader unlock token.
function reviewQueueKey(course:string) {
  const prefix="edit:fsrs:v2:"
  if (!remote) return prefix+JSON.stringify(["local",location.origin,course])
  const user=account()
  if (user?.profile!=="personal" || !user.account_id || !user.workspace_id || !/^[a-f0-9]{64}$/.test(user.workspace_id) ||
      (gateway && readerSession()?.workspace!==user.workspace_id)) return null
  return prefix+JSON.stringify([user.account_id,user.account_generation,user.workspace_id,course])
}

export function FlashcardDeckView({
  notebookId,
  notebookTitle,
  defaultDifficulty = "default",
  refreshNonce = 0,
  focusMode = "view",
  focusNonce = 0,
  onForgeDataChanged,
  onStartForgeJob,
  onOpenSource,
  onAskTutor,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: FlashcardDeckViewProps) {
  const online = useConnection()
  type Pending = {id:string; rating:1|2|3; version:string; request_id:string}
  const pendingKey=reviewQueueKey(notebookId)
  function currentQueue() {
    if (!pendingKey || pendingKey!==reviewQueueKey(notebookId)) throw Error("无法核对评分所属工作区，请回原工作区重试。")
    return pendingKey
  }
  function readPending():Pending[] {
    try {
      const value=JSON.parse(storage("sessionStorage").getItem(currentQueue())??"[]")
      return Array.isArray(value) ? value.filter(p=>p && typeof p.id==="string" && typeof p.version==="string" && p.version &&
        typeof p.request_id==="string" && p.request_id && [1,2,3].includes(p.rating)) : []
    } catch { return [] }
  }
  // The pre-v2 key has no evidence of ownership, even when it has a request ID.
  // Leave its bytes untouched and keep it out of both sync and discard actions.
  const hasLegacy=useMemo(()=>{
    try { return !!storage("sessionStorage").getItem("edit:fsrs:"+notebookId) }
    catch { return false }
  },[notebookId])
  const [pending,setPending]=useState(readPending)
  useEffect(()=>{setPending(readPending())},[pendingKey])
  function storePending(items:Pending[]) {
    const store=storage("sessionStorage")
    const key=currentQueue()
    if (items.length) store.setItem(key,JSON.stringify(items))
    else store.removeItem(key)
    setPending(items)
  }
  const initialCached = pendingKey ? flashcardDeckMemoryCache.get(pendingKey) ?? null : null
  const [deck, setDeck] = useState<FlashcardDeck | null>(() => initialCached)
  const [tab, setTab] = useState<"review" | "manage" | "generate">(() =>
    focusMode === "create" ? "generate" : "review",
  )
  const [round, setRound] = useState<ReviewRound | null>(null)
  const [expiredDay, setExpiredDay] = useState<string>()
  const [browse, setBrowse] = useState(false)
  const [tag, setTag] = useState("")
  const [order, setOrder] = useState<string[]>([])
  const [scoring, setScoring] = useState<string | null>(null)
  const [browseRatings, setBrowseRatings] = useState<Record<string, number>>({})
  const [activeIndex, setActiveIndex] = useState(0)
  const [revealedVersion, setRevealedVersion] = useState<string | null>(null)
  const loadSequence = useRef(0)
  const [loading, setLoading] = useState(() => !initialCached)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [showSources] = useForgeShowSources()
  const viewRef = useRef<HTMLDivElement>(null)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({ available: false, label: "" })
  const [budgetTier, setBudgetTier] = useState<"standard" | "extended">("standard")
  const { available: modelAvailable, label: modelLabel } = modelMeta
  const [batchModalOpen, setBatchModalOpen] = useState(false)
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter((source) => selectedSourceIds.includes(source.id))
  const [selectedCardIds, setSelectedCardIds] = useState<ReadonlySet<string>>(() => new Set())
  const { contentZoomStyle } = useForgeContentZoom()

  // Manual create state
  const [manualType, setManualType] = useState<FlashcardType>("qa")
  const [manualFront, setManualFront] = useState("")
  const [manualBack, setManualBack] = useState("")
  const [manualHint, setManualHint] = useState("")
  const [editingHint, setEditingHint] = useState<{ id: string; hint: string; updatedAt: string } | null>(null)
  const [hintError, setHintError] = useState("")

  // AI batch generate state
  const [genCountMode, setGenCountMode] = useState<FlashcardCountMode>("auto")
  const [genCount, setGenCount] = useState(15)
  const [genFocusTags, setGenFocusTags] = useState<string[]>(["core_keypoints"])
  const [genDifficulty, setGenDifficulty] = useState<ForgeDifficulty>(defaultDifficulty)
  const [genExtraPrompt, setGenExtraPrompt] = useState("")
  const [genAllowFree, setGenAllowFree] = useState(false)
  const [genFocusWeakPoints, setGenFocusWeakPoints] = useState(false)

  const lastConsumedIntentNonce = useRef<number>(0)
  useEffect(() => {
    if (!launchIntent || launchIntent.target !== "flashcards") return
    if (focusMode === "view" && launchIntent.actionMode === "create") return
    if (lastConsumedIntentNonce.current === launchIntent.nonce) return
    lastConsumedIntentNonce.current = launchIntent.nonce
    if (launchIntent.actionMode === "filter") {
      setTab("review")
      startRound()
    } else {
      setTab("generate")
      setGenExtraPrompt(launchIntent.extraPrompt)
      setGenFocusWeakPoints(Boolean(launchIntent.focusWeakPoints))
    }
  }, [launchIntent, focusMode])

  useEffect(() => {
    if (!focusNonce) return
    setTab(focusMode === "create" ? "generate" : "review")
  }, [focusMode, focusNonce])

  useEffect(() => {
    setGenDifficulty(defaultDifficulty)
  }, [defaultDifficulty, notebookId])

  const loadDeck = useCallback(
    async (silent = false) => {
      const sequence = ++loadSequence.current
      if (!silent && (!pendingKey || !flashcardDeckMemoryCache.has(pendingKey))) setLoading(true)
      if (!silent) setError(null)
      try {
        const data = await fetchFlashcardDeck(notebookId)
        if (sequence !== loadSequence.current) return
        if (pendingKey !== reviewQueueKey(notebookId)) return
        if (pendingKey) flashcardDeckMemoryCache.set(pendingKey, data)
        setDeck(data)
      } catch (err) {
        if (sequence !== loadSequence.current) return
        setError(err instanceof Error ? err.message : "加载闪卡盒失败")
      } finally {
        if (sequence === loadSequence.current) setLoading(false)
      }
    },
    [notebookId, pendingKey],
  )

  const lastRefreshNonceRef = useRef(refreshNonce)

  useEffect(() => {
    void loadDeck(false)
    return () => { loadSequence.current++ }
  }, [loadDeck])

  const stalePlan = !!deck?.study_day && deck.study_day === expiredDay
  useEffect(() => {
    if (!deck?.study_day) return
    const nextDay = Date.parse(deck.study_day + "T00:00:00Z") + 86400000
    if (!Number.isFinite(nextDay)) return
    const refresh = () => {
      if (Date.now() < nextDay) return
      setExpiredDay(deck.study_day)
      setRound(null)
      setBrowseRatings({})
      if (online) void loadDeck(true)
    }
    const timer = window.setTimeout(refresh, Math.max(0, nextDay - Date.now() + 500))
    window.addEventListener("focus", refresh)
    return () => { clearTimeout(timer); window.removeEventListener("focus", refresh) }
  }, [deck?.study_day, loadDeck, online])

  useEffect(() => {
    if (refreshNonce > 0 && refreshNonce !== lastRefreshNonceRef.current) {
      lastRefreshNonceRef.current = refreshNonce
      void loadDeck(true)
    }
  }, [refreshNonce, loadDeck])

  // Keep the order stable while FSRS removes rated cards from the server's
  // due queue. Unrated cards still have to be due unless practice was explicit.
  const reviewPane = useRef<HTMLDivElement>(null)
  const stackRef = useRef<HTMLDivElement | null>(null)
  const depthRef = useRef<HTMLDivElement>(null)
  const flipPulseRef = useRef<Animation | null>(null)
  const flyoutGhostsRef = useRef<Set<{ node: HTMLElement; anim: Animation }>>(new Set())
  const ratingPending = useRef(false)
  const clearFlyoutGhosts = useCallback(() => {
    for (const item of flyoutGhostsRef.current) {
      item.anim.cancel()
      item.node.remove()
    }
    flyoutGhostsRef.current.clear()
  }, [])
  useEffect(() => clearFlyoutGhosts, [clearFlyoutGhosts, notebookId, tab])
  const tags = useMemo(() => [...new Set(deck?.cards.flatMap(c => c.tags ?? []))], [deck])
  const queue = useMemo(() => {
    if (!deck) return []
    if (browse) {
      const positions = new Map(order.map((id, i) => [id, i]))
      const cards = deck.cards.filter(c => !tag || c.tags?.includes(tag))
      return order.length ? cards.sort((a, b) =>
        (positions.get(a.id) ?? Infinity) - (positions.get(b.id) ?? Infinity)) : cards
    }
    if (stalePlan) return []
    if (!round) return deck.due_queue
    const all = new Map(deck.cards.map(card => [card.id, card]))
    const due = new Map(deck.due_queue.map(card => [card.id, card]))
    return round.ids.flatMap(id => {
      const card = due.get(id) ?? (round.practice || round.ratings[id] ? all.get(id) : undefined)
      return card ? [card] : []
    })
  }, [deck, round, browse, tag, order, stalePlan])
  const done = browse ? 0 : queue.filter(card => round?.ratings[card.id]).length
  const weak = queue.filter(card => (round?.ratings[card.id] ?? 3) < 3)
  const complete = !browse && queue.length > 0 && done === queue.length
  const safeIndex = Math.min(activeIndex, Math.max(queue.length - 1, 0))
  const currentCard = complete ? undefined : queue[safeIndex]
  const revealed = !!currentCard && revealedVersion === currentCard.id + currentCard.updated_at
  const previousRating = currentCard && ((browse ? browseRatings[currentCard.id] : round?.ratings[currentCard.id])
    ?? pending.find(item => item.id === currentCard.id)?.rating)
  const canScore = !browse || scoring === currentCard?.id

  function switchMode(all: boolean, filter = "", shuffle = false) {
    if (ratingPending.current) return
    const ids = shuffle ? queue.map(c => c.id) : []
    for (let i = ids.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1))
      ;[ids[i], ids[j]] = [ids[j], ids[i]]
    }
    if (ids.length > 1 && ids.every((id, i) => id === queue[i].id)) ids.push(ids.shift()!)
    setOrder(ids)
    setTag(filter)
    setBrowse(all)
    setScoring(null)
    setActiveIndex(0)
    setRevealedVersion(null)
    if (!all) setRound(null)
    reviewPane.current?.focus({ preventScroll: true })
  }

  async function changePlan(choice: number | "extra") {
    if (!online || stalePlan || !deck?.study_day || ratingPending.current) return
    ratingPending.current = true
    setBusy(true)
    setError(null)
    try {
      const key = currentQueue()
      const updated = await updateFlashcardPlan(notebookId, deck, choice)
      if (key !== reviewQueueKey(notebookId)) return
      loadSequence.current++
      flashcardDeckMemoryCache.set(key, updated)
      setDeck(updated)
      if (!browse) {
        setRound(null)
        setActiveIndex(0)
        setRevealedVersion(null)
      }
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法更新计划，请核对最新额度。")
      await loadDeck(true)
    } finally {
      ratingPending.current = false
      setBusy(false)
    }
  }

  function startRound(cards?: FlashcardItem[]) {
    if (ratingPending.current) return
    setBrowse(false)
    setScoring(null)
    setRound(cards ? { practice: true, ids: cards.map(c => c.id), ratings: {} } : null)
    setActiveIndex(0)
    setRevealedVersion(null)
    reviewPane.current?.scrollTo?.(0, 0)
    reviewPane.current?.focus({ preventScroll: true })
  }

  const slide = useRef<HTMLDivElement>(null)
  const incoming = useRef<{ id: string; direction: number; swipe: boolean } | null>(null)
  const sliding = useRef<Animation | null>(null)
  useLayoutEffect(() => {
    const target = incoming.current
    incoming.current = null
    if (slide.current) {
      cancelSpringTransitionCleanup(slide.current)
      slide.current.removeAttribute("data-swipe-dragging")
      slide.current.style.transition = ""
      slide.current.style.transform = ""
    }
    if (!target || target.id !== currentCard?.id || !slide.current?.animate || prefersReducedMotion()) return
    const keyframes: Keyframe[] = target.swipe
      ? [
          { transform: `scale(0.95) translate3d(${target.direction * 28}px, 0, 0)`, opacity: 0.45 },
          { transform: "scale(1) translate3d(0, 0, 0)", opacity: 1 },
        ]
      : [
          { transform: `translate3d(${target.direction * 18}%, 0, 0)`, opacity: 0.45 },
          { transform: "translate3d(0, 0, 0)", opacity: 1 },
        ]
    const animation = slide.current.animate(keyframes, {
      duration: target.swipe ? 210 : 220,
      easing: "cubic-bezier(0.22, 1, 0.36, 1)",
    })
    sliding.current = animation
    return () => {
      animation.cancel()
      sliding.current = null
    }
  }, [currentCard?.id])

  const move = useCallback((next: number, swipe = false) => {
    if (ratingPending.current || next < 0 || next >= queue.length) return
    incoming.current = { id: queue[next].id, direction: Math.sign(next - safeIndex), swipe }
    setRevealedVersion(null)
    setScoring(null)
    setActiveIndex(next)
    reviewPane.current?.scrollTo?.(0, 0)
    reviewPane.current?.focus({ preventScroll: true })
  }, [queue, safeIndex])

  const spawnFlyoutGhost = useCallback((delta: 1 | -1, startDx: number) => {
    if (prefersReducedMotion()) return
    const stackEl = stackRef.current
    const slideEl = slide.current
    if (!stackEl || !slideEl) return
    clearFlyoutGhosts()
    const ghost = slideEl.cloneNode(true) as HTMLDivElement
    ghost.className = "sn-card-flyout-ghost"
    ghost.setAttribute("aria-hidden", "true")
    ghost.inert = true
    ghost.removeAttribute("data-testid")
    ghost.querySelectorAll(".sn-card-leaf").forEach((node) => {
      node.classList.remove("sn-card-leaf")
      node.classList.add("sn-card-ghost-leaf")
    })
    ghost.querySelectorAll("[id], [data-testid]").forEach((node) => {
      node.removeAttribute("id")
      node.removeAttribute("data-testid")
    })
    const startTilt = Math.max(-8, Math.min(8, startDx / 38))
    const endSign = delta === 1 ? -1 : 1
    stackEl.appendChild(ghost)
    const anim = ghost.animate(
      [
        { transform: `translate3d(${startDx.toFixed(2)}px, 0, 0) rotate(${startTilt.toFixed(2)}deg)`, opacity: 1 },
        { transform: `translate3d(${endSign * 112}%, 0, 0) rotate(${endSign * 12}deg)`, opacity: 0 },
      ],
      { duration: 195, easing: "cubic-bezier(0.22, 1, 0.36, 1)", fill: "forwards" },
    )
    const entry = { node: ghost, anim }
    flyoutGhostsRef.current.add(entry)
    const cleanup = () => {
      flyoutGhostsRef.current.delete(entry)
      ghost.remove()
    }
    anim.onfinish = cleanup
    anim.oncancel = cleanup
  }, [clearFlyoutGhosts])

  const cardSwipe = useSwipePager({
    enabled: tab === "review" && Boolean(currentCard) && !busy && queue.length > 1,
    canPrev: safeIndex > 0,
    canNext: safeIndex + 1 < queue.length,
    allowMouseDrag: false,
    allowInteractiveSelector: ".sn-card-face",
    onDragStart: () => {
      sliding.current?.cancel()
      cancelSpringTransitionCleanup(slide.current)
    },
    onDragMove: (state, stack) => {
      const slideEl = slide.current
      if (!slideEl) return
      cancelSpringTransitionCleanup(slideEl)
      slideEl.setAttribute("data-swipe-dragging", "true")
      const tilt = Math.max(-8, Math.min(8, state.dx / 38))
      slideEl.style.transition = "none"
      slideEl.style.transform = `translate3d(${state.dx.toFixed(2)}px, 0, 0) rotate(${tilt.toFixed(2)}deg)`
      stack.style.setProperty("--sn-drag-p", String(Math.min(1, Math.abs(state.dx) / 140)))
    },
    onDragEnd: (result, stack) => {
      stack.style.setProperty("--sn-drag-p", "0")
      const slideEl = slide.current
      if (!slideEl) return
      cancelSpringTransitionCleanup(slideEl)
      slideEl.removeAttribute("data-swipe-dragging")
      if (!result.committed) {
        if (prefersReducedMotion()) {
          slideEl.style.transition = ""
          slideEl.style.transform = ""
        } else {
          slideEl.style.transition = `transform ${SWIPE_SPRING_TRANSITION}`
          slideEl.style.transform = ""
          scheduleSpringTransitionCleanup(slideEl)
        }
      }
    },
    onTurn: (delta, meta) => {
      if (ratingPending.current) return
      const next = safeIndex + delta
      if (next < 0 || next >= queue.length) return
      spawnFlyoutGhost(delta, meta.dx)
      move(next, true)
    },
  })

  const bindStackRef = useCallback((node: HTMLDivElement | null) => {
    stackRef.current = node
    cardSwipe.ref(node)
  }, [cardSwipe.ref])

  const flip = useCallback(() => {
    if (!currentCard || ratingPending.current) return
    if (depthRef.current?.animate && !prefersReducedMotion()) {
      flipPulseRef.current?.cancel()
      flipPulseRef.current = depthRef.current.animate(
        [
          { transform: "scale(1)" },
          { transform: "scale(0.945)", offset: 0.45 },
          { transform: "scale(1)" },
        ],
        { duration: 380, easing: "cubic-bezier(0.32, 0.72, 0, 1)" },
      )
    }
    setScoring(null)
    setRevealedVersion(revealed ? null : currentCard.id + currentCard.updated_at)
    reviewPane.current?.focus({ preventScroll: true })
  }, [currentCard, revealed])

  useEffect(() => {
    // Move keyboard focus out of the launching button. Space must not reopen
    // the feed entry, nor should a delayed fetch take focus from an editor.
    if (tab === "review" && !loading && document.activeElement?.matches(
      '[data-forge-feed-id="flashcard-deck"], .sn-deck-view .sn-forge-seg .is-active',
    )) reviewPane.current?.focus({ preventScroll: true })
  }, [tab, loading, focusNonce])

  useEffect(() => {
    if (tab !== "review" || !currentCard) return
    const onKeyDown = (e: KeyboardEvent) => {
      const pane = reviewPane.current
      const target = e.target as HTMLElement | null
      if (!pane?.getClientRects().length || pane.closest('[hidden], [inert], [data-pane-active="false"]') ||
        e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.isComposing ||
        target?.closest('input, textarea, select, a, summary, dialog, [role="dialog"], [role="textbox"], [role="slider"], [contenteditable]') ||
        document.querySelector('[role="dialog"]:not([hidden]):not([aria-hidden="true"])')?.getClientRects().length) return
      const button = target?.closest("button")
      if (button && (!pane.contains(button) || e.key === " ")) return
      if (e.key === " " || e.code === "Space") {
        e.preventDefault()
        if (!e.repeat) flip()
      } else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault()
        move(safeIndex + (e.key === "ArrowLeft" ? -1 : 1))
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [tab, currentCard, flip, move, safeIndex])

  async function syncPending(){
    if (ratingPending.current || !online) return
    ratingPending.current=true
    setBusy(true)
    setError(null)
    try {
      const session=readerSession()
      currentQueue()
      const workspace=remote ? account()?.workspace_id : undefined
      const signal=session?.controller.signal ?? new AbortController().signal
      const queue=readPending()
      const failures:string[]=[]
      for(const item of queue){
        currentQueue()
        if(session!==readerSession() || !readPending().some(p=>p.request_id===item.request_id)) return
        const failure=await syncQueuedReview(notebookId,item.id,item.rating,item.version,item.request_id,
          {signal,workspace})
        currentQueue()
        if(session!==readerSession()) return
        if(failure) failures.push(failure)
        else storePending(readPending().filter(p=>p.request_id!==item.request_id))
      }
      if(failures.length) setError(failures[0]+" 已停止同步 "+failures.length+" 张，已保留待核对评分。")
      onForgeDataChanged?.()
    } catch(err){
      setError((err instanceof Error ? err.message : "同步失败")+"。已停止同步，请核对最新评分，避免重复提交。")
    } finally {
      await loadDeck(true)
      ratingPending.current=false
      setBusy(false)
    }
  }
  const handleRate = async (rating: 1 | 2 | 3) => {
    if (!currentCard || !revealed || !canScore || previousRating || ratingPending.current) return
    ratingPending.current = true
    setBusy(true)
    setError(null)
    try {
      const waiting=readPending()
      if (waiting.some(p=>p.id===currentCard.id)) throw Error("这张卡已有待同步评分")
      if (!online) {
        if (!currentCard.updated_at) throw Error("无法确认卡片版本，请联网后再试")
        storePending([...waiting,{id:currentCard.id,rating,version:currentCard.updated_at,request_id:crypto.randomUUID()}])
      } else await reviewFlashcard(notebookId, currentCard.id, { rating, base_updated_at: currentCard.updated_at })
      const ratings = { ...round?.ratings, [currentCard.id]: rating }
      const ids = queue.map(card => card.id)
      // Present the next face and re-enable shortcuts together after refreshing FSRS.
      if (online) await loadDeck(true)
      setBrowseRatings(prev => ({ ...prev, [currentCard.id]: rating }))
      if (browse) {
        setScoring(null)
        setOrder(ids)
        setActiveIndex(Math.min(safeIndex + 1, ids.length - 1))
      } else {
        setRound({ practice: !!round?.practice, ids, ratings })
        const next = ids.findIndex((id, index) => index > safeIndex && !ratings[id])
        setActiveIndex(next >= 0 ? next : Math.max(0, ids.findIndex(id => !ratings[id])))
      }
      reviewPane.current?.scrollTo?.(0, 0)
      reviewPane.current?.focus({ preventScroll: true })
      if (online) onForgeDataChanged?.()
    } catch (err) {
      if (online) await loadDeck(true)
      if (online) onForgeDataChanged?.()
      setError(err instanceof Error ? err.message : "提交复习评分失败")
    } finally {
      setRevealedVersion(null)
      ratingPending.current = false
      setBusy(false)
    }
  }

  const handleManualCreate = async () => {
    if (!manualFront.trim() || !manualBack.trim()) return
    setBusy(true)
    setError(null)
    try {
      await createFlashcard(notebookId, {
        card_type: manualType,
        front: manualFront.trim(),
        back: manualBack.trim(),
        hint: manualHint.trim(),
        difficulty: genDifficulty,
      })
      setManualFront("")
      setManualBack("")
      setManualHint("")
      await loadDeck()
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建闪卡失败")
    } finally {
      setBusy(false)
    }
  }

  const basePayload = {
    count: genCountMode === "auto" ? 200 : genCount,
    count_mode: genCountMode,
    focus_tags: genFocusTags,
    card_types: ["qa", "cloze"] as FlashcardType[],
    source_ids: selectedSourceIds,
    difficulty: genDifficulty,
    extra_prompt: genExtraPrompt.trim(),
    allow_free_generation: genAllowFree,
    focus_weak_points: genFocusWeakPoints,
    budget_tier: budgetTier,
    ...modelSelection,
  }
  const selection = useForgeSelection({
    kind: "flashcards", notebookId, modelMeta, modelSelection, modelsReady: modelAvailable,
    selectedReadySources, selectedSourceIds, creatingMode: tab === "generate", extraPrompt: genExtraPrompt,
    allowFreeGen: genAllowFree, followSource: genCountMode === "auto",
    rankingHint: genFocusTags.join(" "),
    busy, setError, setNotice, budgetTier, setBudgetTier, payload: basePayload,
  })

  const handleGenerate = async () => {
    if (busy || !modelAvailable || !selection.canSubmit) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const payload = selection.separate ? await selection.authorize() : basePayload
      if (!payload) return
      if (onStartForgeJob) {
        const countLabel = genCountMode === "auto" ? "AI 按需定数" : `${genCount} 张`
        await onStartForgeJob(
          "flashcards",
          `${notebookTitle} · FSRS 闪卡 (${countLabel})`,
          payload as unknown as Record<string, unknown>,
        )
        onClearLaunchIntent?.()
        setNotice("已提交至后台分批制卡，每批完成自动入库，完成后弹窗提醒。")
      } else {
        await generateFlashcards(notebookId, payload)
        await loadDeck(false)
        onClearLaunchIntent?.()
        setTab("review")
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "批量生成闪卡失败")
    } finally {
      setBusy(false)
    }
  }

  const handleDelete = async (cardId: string) => {
    try {
      await deleteFlashcard(notebookId, cardId)
      await loadDeck()
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除闪卡失败")
    }
  }

  return (
    <div ref={viewRef} className={`sn-forge-view${tab === "review" ? " sn-study-view sn-deck-view" : ""}`} data-testid="forge-flashcards-view">
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-flashcards">
            <Layers size={16} />
          </span>
          <h2 className="sn-forge-header-title">{tab === "review" ? "记忆卡" : deck?.title || `${notebookTitle} · FSRS 闪卡盒`}</h2>
        </div>
        <div className="sn-forge-header-actions">
          {tab !== "review" && deck && (
            <Badge variant="accent" className="sn-mono">
              待复习 {deck.due_count} · 今日已刷 {deck.reviewed_today} · 新卡上限 {deck.daily_new_limit || "不限"}/天
            </Badge>
          )}
          <div className="sn-forge-seg">
            <button
              type="button"
              className={tab === "review" ? "is-active" : ""}
              onClick={() => {
                setTab("review")
                reviewPane.current?.focus({ preventScroll: true })
              }}
            >
              开始复习
            </button>
            <ReaderSlot group="new"><button
              type="button"
              className={tab === "generate" ? "is-active" : ""}
              onClick={() => setTab("generate")}
              data-testid="flashcard-tab-generate"
            >
              AI 批量制卡
            </button></ReaderSlot>
            <button
              type="button"
              className={tab === "manage" ? "is-active" : ""}
              onClick={() => setTab("manage")}
              data-testid="flashcard-tab-manage"
            >
              卡片库 ({deck?.cards.length ?? 0})
            </button>
          </div>
        </div>
      </header></ReaderSlot>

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

      {loading ? (
        <HotPreview course={notebookId} resource="forge/flashcards"><div className="sn-forge-empty">正在加载闪卡盒…</div></HotPreview>
      ) : tab === "review" ? (
        <div className="sn-forge-body sn-study-body" ref={reviewPane} tabIndex={-1}>
          {!browse && online && !pending.length && <ReaderSlot group="manage"><OfflinePack key={notebookId} course={notebookId} cards={queue.filter(c=>!round?.ratings[c.id])} refresh={()=>void loadDeck(true)} /></ReaderSlot>}
          {hasLegacy && <p role="status">旧版评分无法确认所属工作区，已保留在本标签页，不会自动提交。请在原工作区核对。</p>}
          {(!online || pending.length>0) && <section role="status">
            {!online && "离线复习 · 请保持本页打开。"}待同步 {pending.length} 张
            {!!pending.length && <>
              <button className="sn-btn" disabled={!online || busy} onClick={()=>void syncPending()}>同步评分</button>
              <button className="sn-btn" disabled={busy} onClick={()=>{
                if(window.confirm("清除本课程尚未同步的评分？")) {
                  try { storePending([]);startRound() }
                  catch { setError("无法清除评分，请核对工作区和存储权限。") }
                }
              }}>放弃待同步评分</button>
            </>}
          </section>}
          <div className="sn-study-doc sn-review" data-testid={currentCard ? "flashcard-review-card" : undefined}>
            <div className="sn-study-heading">
              <h3>{deck?.title || notebookTitle}</h3>
              <span>{browse ? "浏览 " + (queue.length ? safeIndex + 1 : 0) : "已复习 " + done} / {queue.length}</span>
            </div>
            <div className="sn-deck-modes" role="group" aria-label="闪卡模式">
              <button type="button" aria-pressed={!browse && !round?.practice} disabled={busy} onClick={() => switchMode(false)}>
                今日计划 ({stalePlan ? "待刷新" : deck?.due_count ?? 0})
              </button>
              <button type="button" data-testid="deck-browse" aria-pressed={browse} disabled={busy} onClick={() => switchMode(true)}>
                全部浏览 ({deck?.cards.length ?? 0})
              </button>
              {browse && <>
                <select aria-label="按标签筛选" disabled={busy} value={tag} onChange={e => switchMode(true, e.target.value)}>
                  <option value="">全部标签</option>
                  {tags.filter(Boolean).map(t => <option key={t} value={t}>{t}</option>)}
                </select>
                <button type="button" disabled={busy || queue.length < 2} onClick={() => switchMode(true, tag, true)}>乱序</button>
              </>}
            </div>
            <progress className="sn-study-meter" aria-label={browse ? "闪卡浏览位置" : "闪卡复习进度"}
              value={browse ? (queue.length ? safeIndex + 1 : 0) : done} max={queue.length || 1}/>
            {!currentCard ? (
              <section className="sn-round-finish">
                <span className="sn-study-seal"><CheckCircle2 size={28}/></span>
                <h3>{browse ? tag ? "该标签下暂无闪卡" : "本课还没有闪卡" : stalePlan ? "已跨学习日，请联网刷新今日计划" : complete ? "本轮复习完成" : deck?.due_count ? "本轮已结束，还有待复习的闪卡" : deck?.cards.length ? "今日到期闪卡已全部复习完成" : "本课还没有闪卡"}</h3>
                {complete && <p className="sn-study-text">完全掌握 {done - weak.length} 张，待巩固 {weak.length} 张。</p>}
                <div className="sn-study-actions">
                  {complete && weak.length > 0 && <Button type="button" disabled={busy} onClick={() => startRound(weak)}>
                    <Layers size={16}/>复习待巩固卡片</Button>}
                  {!browse && !!deck?.cards.length && <Button type="button" variant="outline" disabled={busy}
                    data-testid="flashcard-practice-all-btn" onClick={() => switchMode(true)}>
                    <RotateCw size={15}/>{`浏览全部 ${deck.cards.length} 张闪卡`}</Button>}
                  {!complete && <>
                    <Button type="button" onClick={() => setTab("generate")}><Sparkles size={13}/>从资料批量生成闪卡</Button>
                    <Button type="button" variant="outline" onClick={() => setTab("manage")}><Plus size={13}/>手动添加闪卡</Button>
                  </>}
                </div>
              </section>
            ) : <>
              <div className="sn-card-stack" ref={bindStackRef} data-testid="flashcard-content-zoom-layer" style={contentZoomStyle}
                onClick={e => {
                  if (
                    cardSwipe.isClickSuppressed() ||
                    (e.target as Element).closest("button, a, .sn-study-hint, [data-no-swipe]") ||
                    hasActiveTextSelection()
                  ) return
                  flip()
                }}>
                <div key={currentCard.id} className="sn-card-slide" ref={slide}>
                <div className="sn-card-depth" ref={depthRef}>
                <div className="sn-card-leaf" data-flipped={revealed}>
                  {[false, true].map(back => (
                    <div key={String(back)} className={`sn-card-face${back ? " is-back" : ""}`}
                      aria-hidden={back !== revealed} inert={back !== revealed}>
                      <div className="sn-study-row sn-card-meta">
                        <span><Layers size={17}/>{currentCard.card_type === "cloze" ? "挖空记忆卡" : "问答记忆卡"}　/　已复习 {currentCard.reps} 次</span>
                        <span>{String(safeIndex + 1).padStart(2, "0")}　/　{String(queue.length).padStart(2, "0")}</span>
                      </div>
                      <div className="sn-card-content sn-study-text">
                        {!back && <span className="sn-study-seal"><Brain size={28}/></span>}
                        {currentCard.card_type === "cloze" && <ClozeMarkdownContent text={currentCard.front} revealed={back} />}
                        {(back || currentCard.card_type !== "cloze") &&
                          <SafeMarkdownContent content={stripInlineCitationNoise(back ? currentCard.back : currentCard.front)} />}
                        {back && showSources && currentCard.source_citation &&
                          <span data-no-swipe=""><SourceChip label={currentCard.source_citation} sourceId={currentCard.source_id} onOpenSource={onOpenSource}/></span>}
                      </div>
                      <div className="sn-card-cue">
                        {!back && !revealed && currentCard.hint && <span data-no-swipe=""><StudyHint key={currentCard.id} hint={currentCard.hint}/></span>}
                        <button type="button" data-no-swipe="" onClick={flip} data-testid={back ? "flashcard-flip-back" : "flashcard-reveal-btn"}>
                          <FlipHorizontal size={15}/>{back ? "点击返回题面" : "点击卡片查看答案"}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
                </div>
                </div>
              </div>
              <nav className="sn-card-nav" aria-label="闪卡导航">
                <button type="button" disabled={busy || !safeIndex} onClick={() => move(safeIndex - 1)}
                  aria-label="上一张闪卡" data-testid="flashcard-prev-btn"><ChevronLeft size={18}/></button>
                <span aria-hidden="true">{queue.map((card, index) =>
                  Math.abs(index - safeIndex) <= 4 && <i key={card.id} data-current={index === safeIndex}
                    data-rated={browse ? !!browseRatings[card.id] : !!round?.ratings[card.id]}/>)}</span>
                <button type="button" disabled={busy || safeIndex + 1 >= queue.length} onClick={() => move(safeIndex + 1)}
                  aria-label="下一张闪卡" data-testid="flashcard-next-btn"><ChevronRight size={18}/></button>
              </nav>
              {revealed && canScore && <div className="sn-card-mastery" data-testid="flashcard-mastery-bar">
                {RATINGS.map(({ rating, label, Icon, state }) => <button key={rating} type="button"
                  disabled={busy || !!previousRating} aria-pressed={previousRating === rating} data-state={state}
                  onClick={() => void handleRate(rating)} data-testid={`flashcard-rate-${rating}`}>
                  <Icon size={17}/>{label}
                  {previousRating === rating ? <small>本轮已评</small> :
                    !previousRating && currentCard.next_intervals[rating] && <small>{currentCard.next_intervals[rating]}</small>}
                </button>)}
              </div>}
              <div className="sn-card-help">
                {browse ? <>
                  <strong>{previousRating ? "本次已打卡" : canScore ? "评分会更新复习计划" : "浏览不计分"}</strong>
                  {revealed && !previousRating && <button type="button" disabled={busy} data-testid="browse-score"
                    onClick={() => setScoring(canScore ? null : currentCard.id)}>{canScore ? "取消打卡" : "打卡记分"}</button>}
                </> : round?.practice ? <strong>加练评分也会更新复习计划</strong> : <>
                  <span>空格翻面　·　← → 切换卡片</span>
                  <span className="sn-touch-help">点按翻面　·　左右滑动切换</span>
                </>}
                {onAskTutor && <button type="button" data-testid="flashcard-ask-ai-btn"
                  onClick={() => onAskTutor(buildFlashcardAskPrompt(currentCard))}><MessageSquare size={14}/>问 AI</button>}
              </div>
            </>}
            {!!deck && <div className="sn-study-row sn-study-stats">
              {!stalePlan && <span>待复习 {deck.due_count} · 今日已刷 {deck.reviewed_today}</span>}
              <label>每日新卡上限（所有课程）
                <select aria-label="每日新卡上限（所有课程）" disabled={!online || stalePlan || busy || !deck.study_day || !pendingKey}
                  value={deck.daily_new_limit} onChange={e => void changePlan(Number(e.target.value))}>
                  {[...new Set([10, 20, 50, 100, 0, deck.daily_new_limit])].map(n =>
                    <option key={n} value={n}>{n || "不限"}</option>)}
                </select>
              </label>
              <button type="button" disabled={!online || stalePlan || busy || !deck.study_day || !pendingKey || !deck.daily_new_limit}
                onClick={() => void changePlan("extra")}>今日加练 +20 张</button>
              {!stalePlan && !!deck.extra_today && !!deck.daily_new_limit && <span>本课今日额外 +{deck.extra_today} 张</span>}
              {!browse && round && (round.practice || (!currentCard && deck.due_count > 0)) &&
                <button type="button" disabled={busy} onClick={() => startRound()}>切回待复习</button>}
            </div>}
          </div>
        </div>
      ) : tab === "generate" ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card" style={contentZoomStyle}>
            <CreationPlan kind="cards" title={notebookTitle} summary={genCountMode === "fixed" ? genCount + " 张" : "自动规划卡量"}>
              <p>{FLASHCARD_FOCUS_OPTIONS.filter(o => genFocusTags.includes(o.id)).map(o => o.label).join(" · ")}</p>
              <div className="sn-plan-card">问答示例<br/>概念的定义是什么？<hr/>背面 · 定义与应用</div>
              <div className="sn-plan-card">挖空示例<br/>应用这一规律需满足［条件］。</div>
            </CreationPlan>
            <ForgeModelPicker preferFastEffort disabled={busy} onChange={handleModelChange} />
            <ForgeSourcePicker compact
                notebookId={notebookId}
                label="制卡依据来源"
                sources={sources}
                selectedSourceIds={selectedSourceIds}
                onChange={setSelectedSourceIds}
              />
            {selection.budget}
            <ForgeHandoffBanner
              intent={launchIntent}
              target="flashcards"
              description="已自动填入制卡考点提示并勾选薄弱点优先"
              onBackToPath={onBackToPath}
              onClear={() => {
                setGenExtraPrompt("")
                setGenFocusWeakPoints(false)
                onClearLaunchIntent?.()
              }}
            />
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>制卡策略</h3>
              <div className="sn-forge-form-grid">
                <div className="sn-forge-field">
                  <span>卡片数量</span>
                  <div className="sn-forge-seg" data-testid="flashcard-count-mode-toggle">
                    <button
                      type="button"
                      className={genCountMode === "auto" ? "is-active" : ""}
                      onClick={() => setGenCountMode("auto")}
                    >
                      自动数量
                    </button>
                    <button
                      type="button"
                      className={genCountMode === "fixed" ? "is-active" : ""}
                      onClick={() => setGenCountMode("fixed")}
                    >
                      指定数量
                    </button>
                  </div>
                  {genCountMode === "fixed" ? (
                    <NumberStepper
                      value={genCount}
                      onChange={setGenCount}
                      min={1}
                      max={200}
                      step={5}
                      unit="张"
                      defaultValue={15}
                      ariaLabel="生成闪卡数量"
                      inputTestId="flashcard-count-input"
                    />
                  ) : (
                    <span className="sn-forge-field-hint">
                      按资料与重点估算，最多 200 张，超过 25 张分批去重。
                    </span>
                  )}
                </div>
                <div className="sn-forge-field">
                  <span>制卡难度</span>
                  <NotchSlider
                    showHint
                    mode="track"
                    ariaLabel="制卡难度"
                    value={genDifficulty}
                    options={FORGE_DIFFICULTY_OPTIONS}
                    onChange={(next) => setGenDifficulty(next)}
                  />
                </div>
              </div>
            </section>
            <CustomOptions error={error} tags={[genAllowFree && "自由制卡",!!genExtraPrompt && "补充要求",genFocusWeakPoints && "薄弱点",genFocusTags.join()!=="core_keypoints" && "侧重点"]}>
            <div className="sn-forge-form-group">
              <div className="sn-forge-group-head">
                <h3 className="sn-forge-group-title">制卡侧重点与资料范围</h3>
              </div>
              <div className="sn-forge-sources-box">
                <div className="sn-forge-sources-head">
                  <span>制卡重点（可多选或自定义）</span>
                </div>
                <TagPicker
                  allowCustom
                  maxItems={8}
                  ariaLabel="制卡侧重点"
                  placeholder="选择或输入侧重点后按 Enter…"
                  selected={genFocusTags}
                  options={FLASHCARD_FOCUS_OPTIONS.map((opt) => ({
                    value: opt.id,
                    label: opt.label,
                  }))}
                  onChange={setGenFocusTags}
                />
              </div>


              <label className="sn-forge-switch-row" data-testid="flashcard-free-gen-toggle">
                <span className="sn-forge-switch-copy">
                  <strong>自由制卡（不限课程资料）</strong>
                  <small>无需导入资料，围绕主题或补充要求批量制卡</small>
                </span>
                <SettingSwitch
                  checked={genAllowFree}
                  onChange={(e) => {
                    const next = e.target.checked
                    setGenAllowFree(next)
                    if (next) setSelectedSourceIds([])
                  }}
                />
              </label>

              <label className="sn-forge-field">
                <span>补充制卡提示词（可选）</span>
                <textarea
                  rows={2}
                  className="sn-forge-textarea"
                  placeholder="例如：优先把易混定理和关键公式做成挖空卡…"
                  value={genExtraPrompt}
                  onChange={(e) => setGenExtraPrompt(e.target.value)}
                />
              </label>
            </div>
              <label className="sn-forge-switch-row" data-testid="flashcard-focus-weak-toggle">
                <span className="sn-forge-switch-copy">
                  <strong>优先覆盖本课薄弱考点与对话盲区</strong>
                  <small>结合盲区台账与高频错题为薄弱知识点优先制卡</small>
                </span>
                <SettingSwitch
                  checked={genFocusWeakPoints}
                  onChange={(e) => setGenFocusWeakPoints(e.target.checked)}
                />
              </label>
            </CustomOptions>
            {selection.controls}
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={genAllowFree} available={modelAvailable}>{genCountMode === "fixed" ? genCount + " 张" : "自动规划卡量"}</PlanSummary>
              <div className="sn-forge-form-footer-actions">
                <Button
                  type="button"
                  variant="outline"
                  disabled={busy || !modelAvailable || selection.separate}
                  onClick={() => setBatchModalOpen(true)}
                  data-allow-without-source="true"
                  data-testid="flashcards-batch-open-btn"
                >
                  <Layers size={14} />
                  <span>批量生成</span>
                </Button>
                <Button
                  type="button"
                  variant="default"
                  disabled={busy || !modelAvailable || !selection.canSubmit}
                  onClick={() => void handleGenerate()}
                  data-testid="flashcard-generate-btn"
                >
                  <Sparkles size={14} />
                  <span>{busy ? "正在提交任务…" : "批量生成闪卡"}</span>
                </Button>
              </div>
            </div>
          </div>
          <ForgeBatchModal
            open={batchModalOpen}
            onClose={() => setBatchModalOpen(false)}
            notebookId={notebookId}
            notebookTitle={notebookTitle}
            kind="flashcards"
            sources={sources}
            initialSourceIds={selectedSourceIds}
            sharedConfig={{
              budget_tier: budgetTier,
              count: genCount,
              count_mode: genCountMode,
              focus_tags: genFocusTags,
              card_types: ["qa", "cloze"],
              difficulty: genDifficulty,
              allow_free_generation: genAllowFree,
              focus_weak_points: genFocusWeakPoints,
              ...modelSelection,
            }}
            initialPrompt={genExtraPrompt}
            modelLabel={modelLabel}
            modelAvailable={modelAvailable}
            summaryTags={[
              genCountMode === "auto" ? "AI 自动卡量" : `每项 ${genCount} 张`,
              FORGE_DIFFICULTY_OPTIONS.find((d) => d.value === genDifficulty)?.shortLabel ?? genDifficulty,
              "自动按章/资料打标签",
            ]}
            onCreated={(batch) => {
              setNotice(`已创建批量制卡队列「${batch.title}」（共 ${batch.total_items} 项），可在右侧 Forge 批量队列查看进度。`)
              onForgeDataChanged?.()
            }}
          />
        </div>
      ) : (
        <div className="sn-forge-body">
          <div className="sn-forge-zoom-content" style={contentZoomStyle}>
          <div className="sn-forge-form-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong style={{ fontSize: "var(--sn-type-ui, 14px)" }}>手动新增闪卡</strong>
              <div className="sn-forge-seg">
                <button
                  type="button"
                  className={manualType === "qa" ? "is-active" : ""}
                  onClick={() => setManualType("qa")}
                >
                  问答卡
                </button>
                <button
                  type="button"
                  className={manualType === "cloze" ? "is-active" : ""}
                  onClick={() => setManualType("cloze")}
                >
                  挖空卡
                </button>
              </div>
            </div>
            <textarea
              rows={2}
              className="sn-forge-textarea"
              placeholder={
                manualType === "cloze"
                  ? "正面内容（用 {{c1::关键词}} 标记挖空）…"
                  : "正面问题…"
              }
              value={manualFront}
              onChange={(e) => setManualFront(e.target.value)}
            />
            <textarea
              rows={2}
              className="sn-forge-textarea"
              placeholder="背面答案与解析…"
              value={manualBack}
              onChange={(e) => setManualBack(e.target.value)}
            />
            <AutoGrowTextarea className="sn-forge-input" minRows={1} maxRows={3} allowNewlines={false}
              maxLength={100} value={manualHint}
              aria-label="闪卡提示（可选）" placeholder="提示（可选，写一句思考线索）"
              onChange={(event) => setManualHint(event.target.value)} />
            <div className="sn-forge-form-footer">
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={busy || !manualFront.trim() || !manualBack.trim()}
                onClick={() => void handleManualCreate()}
              >
                <Plus size={13} />
                <span>加入闪卡盒</span>
              </Button>
            </div>
          </div>

          {deck && deck.cards.length > 0 && (
            <div className="sn-forge-paper-ops">
              <PublishForgeSourceButton
                notebookId={notebookId}
                selection={{ kind: "flashcards", card_ids: deck.cards.filter((c) => selectedCardIds.has(c.id)).map((c) => c.id) }}
                label="所选闪卡加入来源"
                onPublished={setNotice}
                onOpenSource={onOpenSource}
              />
            </div>
          )}
          {(deck?.cards ?? []).map((c) => (
            <div key={c.id} className="sn-forge-quiz-card">
              <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  <label className="sn-forge-choice-hint">
                    <input type="checkbox" aria-label={`选择闪卡：${c.front.slice(0, 72)}`} checked={selectedCardIds.has(c.id)}
                      onChange={(event) => {
                        const checked = event.currentTarget.checked
                        setSelectedCardIds((previous) => {
                          const next = new Set(previous)
                          if (checked) next.add(c.id)
                          else next.delete(c.id)
                          return next
                        })
                      }} />
                    选入来源
                  </label>
                  <Badge variant="secondary">{c.card_type === "cloze" ? "挖空" : "问答"}</Badge>
                  <Badge variant={c.is_due ? "accent" : "outline"} className="sn-mono">
                    {c.is_due ? "待复习" : `下次 ${c.due_at.slice(0, 10)}`}
                  </Badge>
                </div>
                <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                  {onAskTutor && (
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="sn-forge-ask-ai-btn"
                      onClick={() => onAskTutor(buildFlashcardAskPrompt(c))}
                    >
                      <MessageSquare size={12.5} />
                      <span>问 AI</span>
                    </Button>
                  )}
                  <Button type="button" size="sm" variant="ghost" onClick={() => {
                    setHintError("")
                    setEditingHint({ id: c.id, hint: c.hint ?? "", updatedAt: c.updated_at })
                  }}>{c.hint ? "编辑提示" : "添加提示"}</Button>
                  <button
                    type="button"
                    className="sn-forge-icon-btn is-danger"
                    onClick={() => void handleDelete(c.id)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              </div>
              <div className="sn-flashcard-lib-front">
                {c.card_type === "cloze" ? (
                  <ClozeMarkdownContent text={c.front} revealed />
                ) : (
                  <SafeMarkdownContent content={stripInlineCitationNoise(c.front)} />
                )}
              </div>
              <div className="sn-flashcard-lib-back">
                <SafeMarkdownContent content={stripInlineCitationNoise(c.back)} />
              </div>
            </div>
          ))}
          </div>
        </div>
      )}
      {editingHint && <ForgeActionDialog title="编辑闪卡提示" onClose={() => { if (!busy) setEditingHint(null) }}>
        <label className="sn-forge-action-choice">
          <span>提示（可选）</span>
          <AutoGrowTextarea className="sn-forge-input" minRows={1} maxRows={3} allowNewlines={false}
            maxLength={100} value={editingHint.hint} disabled={busy}
            onChange={(event) => setEditingHint({ ...editingHint, hint: event.target.value })} />
        </label>
        {hintError && <p role="alert">{hintError}</p>}
        <div className="sn-forge-action-buttons">
          <Button type="button" variant="outline" disabled={busy} onClick={() => setEditingHint(null)}>取消</Button>
          <Button type="button" disabled={busy} onClick={async () => {
            setBusy(true)
            setHintError("")
            try {
              await updateFlashcard(notebookId, editingHint.id, { hint: editingHint.hint, base_updated_at: editingHint.updatedAt })
              await loadDeck(true)
              setEditingHint(null)
            } catch (error) {
              await loadDeck(true)
              setHintError(error instanceof Error ? error.message : "保存提示失败")
            } finally {
              setBusy(false)
            }
          }}>保存</Button>
        </div>
      </ForgeActionDialog>}
      <PassageSelectionBar
        containerRef={viewRef}
        notebookId={notebookId}
        contextTitle={`${notebookTitle} · 闪卡`}
        onAskTutor={onAskTutor}
        onForgeDataChanged={onForgeDataChanged}
        enabled={!loading && tab !== "generate"}
        testId="flashcards-selection-toolbar"
      />
    </div>
  )
}
