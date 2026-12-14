import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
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
import { ForgeModelPicker } from "./ForgeModelPicker"
import { NotchSlider, TagPicker } from "../motion"
import { ForgeActionDialog } from "./ForgeActionDialog"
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
  updateFlashcard,
  type FlashcardCountMode,
  type FlashcardDeck,
  type FlashcardItem,
  type FlashcardType,
  type ForgeJobKind,
  type ForgeModelSelection,
} from "./forgeApi"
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
  const initialCached = flashcardDeckMemoryCache.get(notebookId) ?? null
  const [deck, setDeck] = useState<FlashcardDeck | null>(() => initialCached)
  const [tab, setTab] = useState<"review" | "manage" | "generate">(() =>
    focusMode === "create" ? "generate" : "review",
  )
  const [round, setRound] = useState<ReviewRound | null>(null)
  const [activeIndex, setActiveIndex] = useState(0)
  const [revealedVersion, setRevealedVersion] = useState<string | null>(null)
  const loadSequence = useRef(0)
  const [loading, setLoading] = useState(() => !initialCached)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [showSources] = useForgeShowSources()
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
      if (!silent && !flashcardDeckMemoryCache.has(notebookId)) setLoading(true)
      if (!silent) setError(null)
      try {
        const data = await fetchFlashcardDeck(notebookId)
        if (sequence !== loadSequence.current) return
        flashcardDeckMemoryCache.set(notebookId, data)
        setDeck(data)
      } catch (err) {
        if (sequence !== loadSequence.current) return
        setError(err instanceof Error ? err.message : "加载闪卡盒失败")
      } finally {
        if (sequence === loadSequence.current) setLoading(false)
      }
    },
    [notebookId],
  )

  useEffect(() => {
    void loadDeck(false)
  }, [loadDeck])

  useEffect(() => {
    if (refreshNonce > 0) {
      void loadDeck(true)
    }
  }, [refreshNonce, loadDeck])

  // Keep the order stable while FSRS removes rated cards from the server's
  // due queue. Unrated cards still have to be due unless practice was explicit.
  const reviewPane = useRef<HTMLDivElement>(null)
  const ratingPending = useRef(false)
  const pointer = useRef<{ x: number; y: number; moved: boolean } | null>(null)
  const queue = useMemo(() => {
    if (!deck) return []
    if (!round) return deck.due_queue
    const all = new Map(deck.cards.map(card => [card.id, card]))
    const due = new Map(deck.due_queue.map(card => [card.id, card]))
    return round.ids.flatMap(id => {
      const card = due.get(id) ?? (round.practice || round.ratings[id] ? all.get(id) : undefined)
      return card ? [card] : []
    })
  }, [deck, round])
  const done = queue.filter(card => round?.ratings[card.id]).length
  const weak = queue.filter(card => (round?.ratings[card.id] ?? 3) < 3)
  const complete = queue.length > 0 && done === queue.length
  const safeIndex = Math.min(activeIndex, Math.max(queue.length - 1, 0))
  const currentCard = complete ? undefined : queue[safeIndex]
  const revealed = !!currentCard && revealedVersion === currentCard.id + currentCard.updated_at
  const previousRating = currentCard && round?.ratings[currentCard.id]

  function startRound(cards?: FlashcardItem[]) {
    if (ratingPending.current) return
    setRound(cards ? { practice: true, ids: cards.map(c => c.id), ratings: {} } : null)
    setActiveIndex(0)
    setRevealedVersion(null)
    reviewPane.current?.scrollTo(0, 0)
    reviewPane.current?.focus({ preventScroll: true })
  }

  const move = useCallback((next: number) => {
    if (ratingPending.current || next < 0 || next >= queue.length) return
    setRevealedVersion(null)
    setActiveIndex(next)
    reviewPane.current?.scrollTo(0, 0)
    reviewPane.current?.focus({ preventScroll: true })
  }, [queue.length])

  const flip = useCallback(() => {
    if (!currentCard || ratingPending.current) return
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
        target?.closest('input, textarea, select, a, summary, dialog, [role="dialog"], [contenteditable]') ||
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

  useEffect(() => {
    if (!revealed) return
    const pane = reviewPane.current
    const controls = pane?.querySelector(".sn-card-mastery")
    const card = pane?.querySelector(".sn-card-stack")
    if (!pane || !controls || !card) return
    const extra = controls.getBoundingClientRect().bottom - pane.getBoundingClientRect().bottom + 10
    if (extra > 0) pane.scrollTop += Math.max(0, Math.min(extra, card.getBoundingClientRect().top - pane.getBoundingClientRect().top))
  }, [revealed])

  const handleRate = async (rating: 1 | 2 | 3) => {
    if (!currentCard || !revealed || previousRating || ratingPending.current) return
    ratingPending.current = true
    setBusy(true)
    setError(null)
    try {
      await reviewFlashcard(notebookId, currentCard.id, { rating, base_updated_at: currentCard.updated_at })
      const ratings = { ...round?.ratings, [currentCard.id]: rating }
      const ids = queue.map(card => card.id)
      // Present the next face and re-enable shortcuts together after refreshing FSRS.
      await loadDeck(true)
      setRound({ practice: !!round?.practice, ids, ratings })
      const next = ids.findIndex((id, index) => index > safeIndex && !ratings[id])
      setActiveIndex(next >= 0 ? next : Math.max(0, ids.findIndex(id => !ratings[id])))
      reviewPane.current?.scrollTo(0, 0)
      reviewPane.current?.focus({ preventScroll: true })
      onForgeDataChanged?.()
    } catch (err) {
      await loadDeck(true)
      onForgeDataChanged?.()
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

  const handleGenerate = async () => {
    setBusy(true)
    setError(null)
    setNotice(null)
    const payload = {
      count: genCountMode === "auto" ? 200 : genCount,
      count_mode: genCountMode,
      focus_tags: genFocusTags,
      card_types: ["qa", "cloze"] as FlashcardType[],
      source_ids: selectedSourceIds,
      difficulty: genDifficulty,
      extra_prompt: genExtraPrompt.trim(),
      allow_free_generation: genAllowFree,
      focus_weak_points: genFocusWeakPoints,
      ...modelSelection,
    }
    try {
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
    <div className={`sn-forge-view${tab === "review" ? " sn-study-view sn-deck-view" : ""}`} data-testid="forge-flashcards-view">
      <header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-flashcards">
            <Layers size={16} />
          </span>
          <h2 className="sn-forge-header-title">{tab === "review" ? "记忆卡" : deck?.title || `${notebookTitle} · FSRS 闪卡盒`}</h2>
        </div>
        <div className="sn-forge-header-actions">
          {tab !== "review" && deck && (
            <Badge variant="accent" className="sn-mono">
              待复习 {deck.due_count} · 今日已刷 {deck.reviewed_today} · 新卡上限 {deck.daily_new_limit}/天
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
            <button
              type="button"
              className={tab === "generate" ? "is-active" : ""}
              onClick={() => setTab("generate")}
              data-testid="flashcard-tab-generate"
            >
              AI 批量制卡
            </button>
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
      </header>

      {error && (
        <div className="sn-forge-alert is-error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="sn-forge-alert is-info" role="status">
          {notice}
        </div>
      )}

      {loading ? (
        <div className="sn-forge-empty">正在加载闪卡盒…</div>
      ) : tab === "review" ? (
        <div className="sn-forge-body sn-study-body" ref={reviewPane} tabIndex={-1}>
          <div className="sn-study-doc sn-review" data-testid={currentCard ? "flashcard-review-card" : undefined}>
            <div className="sn-study-heading">
              <h3>{deck?.title || notebookTitle}</h3>
              <span>已复习 {done} / {queue.length}</span>
            </div>
            <progress className="sn-study-meter" aria-label="闪卡复习进度" value={done} max={queue.length || 1}/>
            {!currentCard ? (
              <section className="sn-round-finish">
                <span className="sn-study-seal"><CheckCircle2 size={28}/></span>
                <h3>{complete ? "本轮复习完成" : deck?.due_count ? "本轮已结束，还有待复习的闪卡" : deck?.cards.length ? "今日到期闪卡已全部复习完成" : "本课还没有闪卡"}</h3>
                {complete && <p className="sn-study-text">完全掌握 {done - weak.length} 张，待巩固 {weak.length} 张。</p>}
                <div className="sn-study-actions">
                  {complete && weak.length > 0 && <Button type="button" disabled={busy} onClick={() => startRound(weak)}>
                    <Layers size={16}/>复习待巩固卡片</Button>}
                  {!!deck?.cards.length && <Button type="button" variant="outline" disabled={busy}
                    data-testid="flashcard-practice-all-btn" onClick={() => startRound(deck.cards)}>
                    <RotateCw size={15}/>{complete ? "重练全部" : `浏览全部 ${deck.cards.length} 张闪卡`}</Button>}
                  {!complete && <>
                    <Button type="button" onClick={() => setTab("generate")}><Sparkles size={13}/>从资料批量生成闪卡</Button>
                    <Button type="button" variant="outline" onClick={() => setTab("manage")}><Plus size={13}/>手动添加闪卡</Button>
                  </>}
                </div>
              </section>
            ) : <>
              <div className="sn-card-stack" data-testid="flashcard-content-zoom-layer" style={contentZoomStyle}
                onPointerDown={e => {
                  pointer.current = { x: e.clientX, y: e.clientY, moved: false }
                }}
                onPointerMove={e => {
                  const p = pointer.current
                  if (p && Math.hypot(e.clientX - p.x, e.clientY - p.y) > 9) p.moved = true
                }}
                onPointerCancel={() => { if (pointer.current) pointer.current.moved = true }}
                onPointerUp={e => {
                  const p = pointer.current
                  if (!p || (e.target as Element).closest("button, a, .sn-study-hint")) return
                  const dx = e.clientX - p.x
                  if (Math.abs(dx) > 48 && Math.abs(dx) > 1.5 * Math.abs(e.clientY - p.y)
                    && !window.getSelection()?.toString().trim()) {
                    p.moved = true
                    move(safeIndex + (dx > 0 ? -1 : 1))
                  }
                }}
                onClick={e => {
                  if (pointer.current?.moved || (e.target as Element).closest("button, a, .sn-study-hint")
                    || window.getSelection()?.toString().trim()) return
                  flip()
                }}>
                <div key={currentCard.id} className="sn-card-leaf" data-flipped={revealed}>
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
                          <SourceChip label={currentCard.source_citation} sourceId={currentCard.source_id} onOpenSource={onOpenSource}/>}
                      </div>
                      <div className="sn-card-cue">
                        {!back && !revealed && currentCard.hint && <StudyHint key={currentCard.id} hint={currentCard.hint}/>}
                        <button type="button" onClick={flip} data-testid={back ? "flashcard-flip-back" : "flashcard-reveal-btn"}>
                          <FlipHorizontal size={15}/>{back ? "点击返回题面" : "点击卡片查看答案"}
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              <nav className="sn-card-nav" aria-label="闪卡导航">
                <button type="button" disabled={busy || !safeIndex} onClick={() => move(safeIndex - 1)}
                  aria-label="上一张闪卡" data-testid="flashcard-prev-btn"><ChevronLeft size={18}/></button>
                <span aria-hidden="true">{queue.map((card, index) =>
                  Math.abs(index - safeIndex) <= 4 && <i key={card.id} data-current={index === safeIndex}
                    data-rated={!!round?.ratings[card.id]}/>)}</span>
                <button type="button" disabled={busy || safeIndex + 1 >= queue.length} onClick={() => move(safeIndex + 1)}
                  aria-label="下一张闪卡" data-testid="flashcard-next-btn"><ChevronRight size={18}/></button>
              </nav>
              {revealed && <div className="sn-card-mastery" data-testid="flashcard-mastery-bar">
                {RATINGS.map(({ rating, label, Icon, state }) => <button key={rating} type="button"
                  disabled={busy || !!previousRating} aria-pressed={previousRating === rating} data-state={state}
                  onClick={() => void handleRate(rating)} data-testid={`flashcard-rate-${rating}`}>
                  <Icon size={17}/>{label}
                  {previousRating === rating ? <small>本轮已评</small> :
                    !previousRating && currentCard.next_intervals[rating] && <small>{currentCard.next_intervals[rating]}</small>}
                </button>)}
              </div>}
              <div className="sn-card-help">
                {round?.practice ? <strong>加练评分也会更新复习计划</strong> : <>
                  <span>空格翻面　·　← → 切换卡片</span>
                  <span className="sn-touch-help">点按翻面　·　左右滑动切换</span>
                </>}
                {onAskTutor && <button type="button" data-testid="flashcard-ask-ai-btn"
                  onClick={() => onAskTutor(buildFlashcardAskPrompt(currentCard))}><MessageSquare size={14}/>问 AI</button>}
              </div>
            </>}
            {!!deck && <div className="sn-study-row sn-study-stats">
              <span>待复习 {deck.due_count} · 今日已刷 {deck.reviewed_today} · 新卡上限 {deck.daily_new_limit}/天</span>
              {round && (round.practice || (!currentCard && deck.due_count > 0)) &&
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
            <ForgeSourcePicker compact
                notebookId={notebookId}
                label="制卡依据来源"
                sources={sources}
                selectedSourceIds={selectedSourceIds}
                onChange={setSelectedSourceIds}
              />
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
            <div className="sn-forge-form-group">
              <div className="sn-forge-group-head">
                <h3 className="sn-forge-group-title">制卡策略</h3>
                <p className="sn-forge-group-desc">选择用于提炼考点的模型、数量规划与难度档位</p>
              </div>
              <div className="sn-forge-form-grid">
                <div className="sn-forge-field">
                  <span>生成数量策略</span>
                  <div className="sn-forge-seg" data-testid="flashcard-count-mode-toggle">
                    <button
                      type="button"
                      className={genCountMode === "auto" ? "is-active" : ""}
                      onClick={() => setGenCountMode("auto")}
                    >
                      AI 智能按需定数
                    </button>
                    <button
                      type="button"
                      className={genCountMode === "fixed" ? "is-active" : ""}
                      onClick={() => setGenCountMode("fixed")}
                    >
                      指定固定张数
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
                      由 AI 根据所选资料密度与侧重点自动规划数量（上限 200 张，超出 25 张自动分批去重）。
                    </span>
                  )}
                </div>
                <div className="sn-forge-field">
                  <span>制卡难度档位</span>
                  <NotchSlider
                    showHint
                    ariaLabel="制卡难度档位"
                    value={genDifficulty}
                    options={FORGE_DIFFICULTY_OPTIONS}
                    onChange={(next) => setGenDifficulty(next)}
                  />
                </div>
              </div>
            </div>

            <div className="sn-forge-form-group">
              <div className="sn-forge-group-head">
                <h3 className="sn-forge-group-title">制卡侧重点与资料范围</h3>
              </div>
              <div className="sn-forge-sources-box">
                <div className="sn-forge-sources-head">
                  <span>制卡侧重点（可多选或自定义输入，辅助 AI 决定出卡粒度与数量）</span>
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


              <label className="sn-forge-free-toggle" data-testid="flashcard-free-gen-toggle">
                <input
                  type="checkbox"
                  checked={genAllowFree}
                  onChange={(e) => {
                    const next = e.target.checked
                    setGenAllowFree(next)
                    if (next) setSelectedSourceIds([])
                  }}
                />
                <span>
                  <strong>自由制卡（不限课程资料）</strong>
                  <small>无需导入资料即可围绕课程主题或补充提示词批量制卡</small>
                </span>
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

            <details className="sn-plan-model">
              <summary>高级设置与模型 <small>{modelAvailable ? "已选择模型" : "检查可用模型"}</small></summary>
              <label className="sn-forge-free-toggle" data-testid="flashcard-focus-weak-toggle">
                <input
                  type="checkbox"
                  checked={genFocusWeakPoints}
                  onChange={(e) => setGenFocusWeakPoints(e.target.checked)}
                />
                <span>
                  <strong>优先覆盖本课薄弱考点与对话盲区</strong>
                  <small>自动结合本课 L2 盲区台账与高频错题为薄弱知识点优先制作记忆卡</small>
                </span>
              </label>
              <ForgeModelPicker preferFastEffort disabled={busy} onChange={handleModelChange} />
            </details>
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={genAllowFree} available={modelAvailable}>{genCountMode === "fixed" ? genCount + " 张" : "自动规划卡量"}</PlanSummary>
              <Button
                type="button"
                variant="default"
                disabled={busy || !modelAvailable}
                onClick={() => void handleGenerate()}
                data-testid="flashcard-generate-btn"
              >
                <Sparkles size={14} />
                <span>{busy ? "正在提交任务…" : "批量生成闪卡"}</span>
              </Button>
            </div>
          </div>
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
            <input className="sn-forge-input" maxLength={100} value={manualHint}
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
          <input className="sn-forge-input" maxLength={100} value={editingHint.hint} disabled={busy}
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
    </div>
  )
}
