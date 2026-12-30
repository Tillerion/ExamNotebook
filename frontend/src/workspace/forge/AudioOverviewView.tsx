import { CustomOptions } from "./CustomOptions"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { ChevronDown, ChevronUp, LayoutTemplate, Settings2 } from "lucide-react"
import {ReaderDelete, ReaderSlot} from "../ReaderBar"
import { useTabWork } from "../tabs/tabProtection"
import { SelectDropdown, SettingSwitch } from "../components"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { usePreviewDraft } from "./usePreviewDraft"
import {
  Download,
  Headphones,
  ListChecks,
  Loader2,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Sparkles,
  Trash2,
  Volume2,
} from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { DraftCardSkeleton } from "../motion"
import { PROVIDER_HUB_CHANGED_EVENT } from "../settings/providerHubApi"
import { useForgeSelection } from "./ForgeSelection"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { ForgeTtsModelPicker } from "./ForgeTtsModelPicker"
import { NumberStepper } from "./NumberStepper"
import {
  audioOverviewDownloadUrl,
  createAudioOverview,
  deleteAudioOverview,
  downloadForgeFileBlob,
  fetchAudioOverviewBlob,
  listAudioOverviews,
  listTtsOptions,
  previewAudioScript,
  previewTtsVoiceBlob,
  type AudioFormatMode,
  type AudioOverviewItem,
  type AudioScriptTurn,
  type AudioStyleTone,
  type ForgeJobKind,
  type ForgeModelSelection,
  type TtsModelOption,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

const audioCache = new Map<string, AudioOverviewItem[]>()

const STYLE_TONE_OPTIONS: readonly { value: AudioStyleTone; label: string; hint: string }[] = [
  { value: "conversational", label: "轻松聊透", hint: "像朋友聊天复盘，多生活类比、节奏自然" },
  { value: "exam_sprint", label: "考前串讲", hint: "直击高频考点、常见陷阱与对比记忆口诀" },
  { value: "deep_story", label: "悬念拆解", hint: "先抛反直觉现象，再剥洋葱式拆清底层原理" },
]

const PLAYBACK_RATES = [0.75, 1.0, 1.25, 1.5, 2.0] as const

function formatClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0))
  const mm = Math.floor(s / 60)
  const ss = s % 60
  return `${mm}:${String(ss).padStart(2, "0")}`
}

export interface AudioOverviewViewProps {
  notebookId: string
  notebookTitle: string
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusAssetId?: string | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (id: string, title?: string) => void
  onForgeDataChanged?: () => void
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
}

export function AudioOverviewView({
  notebookId,
  notebookTitle,
  refreshNonce = 0,
  focusMode = "view",
  focusAssetId = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onForgeDataChanged,
  onStartForgeJob,
}: AudioOverviewViewProps) {
  const initialCached = audioCache.get(notebookId)
  const [items, setItems] = useState<AudioOverviewItem[]>(() => initialCached ?? [])
  const [loading, setLoading] = useState(() => !initialCached)
  const [activeId, setActiveId] = useState<string | null>(
    () => (focusAssetId && initialCached?.some((a) => a.id === focusAssetId) ? focusAssetId : initialCached?.[0]?.id ?? null),
  )
  const [creatingMode, setCreatingMode] = useState(() =>
    focusMode === "create" ? true : initialCached ? initialCached.length === 0 : false,
  )
  const [busy, setBusy] = useState(false)
  const [loadingScript, setLoadingScript] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [budgetTier, setBudgetTier] = useState<"standard" | "extended">("standard")
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({ available: false, label: "" })
  const modelAvailable = modelMeta.available
  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const selectedReadySources = sources.filter(source => selectedSourceIds.includes(source.id))

  // TTS engine & voice controls
  const [ttsModels, setTtsModels] = useState<TtsModelOption[]>([])
  const [refreshingTts, setRefreshingTts] = useState(false)
  const [ttsNotice, setTtsNotice] = useState<string | null>(null)
  const [selectedTtsKey, setSelectedTtsKey] = useState("")
  const ttsSelectionRef = useRef("")
  const ttsLoadRevision = useRef(0)
  const [hostVoice, setHostVoice] = useState<string>("zh-CN-XiaoxiaoNeural")
  const [guestVoice, setGuestVoice] = useState<string>("zh-CN-YunxiNeural")
  const [ttsSpeed, setTtsSpeed] = useState<number>(1.0)
  const [previewingSlot, setPreviewingSlot] = useState<"host" | "guest" | null>(null)
  const [playingPreviewSlot, setPlayingPreviewSlot] = useState<"host" | "guest" | null>(null)
  const previewAudioRef = useRef<HTMLAudioElement | null>(null)
  const previewObjectUrlRef = useRef<string | null>(null)

  // Builder form state
  const [title, setTitle] = useState("")
  const [modelsExpanded, setModelsExpanded] = useState(() =>
    typeof window === "undefined" ? true : window.innerWidth > 640,
  )
  const [formatMode, setFormatMode] = useState<AudioFormatMode>("duo_podcast")
  const [styleTone, setStyleTone] = useState<AudioStyleTone>("conversational")
  const [targetMinutes, setTargetMinutes] = useState(3)
  const [extraPrompt, setExtraPrompt] = useState("")
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [focusWeakPoints, setFocusWeakPoints] = useState(false)
  const [reviewScriptFirst, setReviewScriptFirst] = useState(false)
  const [scriptDraft, setScriptDraft, beginPreview] = usePreviewDraft<AudioScriptTurn[]>()
  useTabWork(loadingScript || !!scriptDraft)
  const draftingOnly = reviewScriptFirst && !scriptDraft

  // Player state (IDM-proof same-origin Blob playback)
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const [audioBlobUrl, setAudioBlobUrl] = useState<string>("")
  const [audioLoading, setAudioLoading] = useState(false)
  const [downloadingMp3, setDownloadingMp3] = useState(false)
  const [playing, setPlaying] = useState(false)
  const [currentTime, setCurrentTime] = useState(0)
  const [duration, setDuration] = useState(0)
  const [playbackRate, setPlaybackRate] = useState<number>(1.0)

  const selectedTtsModel = useMemo(
    () => ttsModels.find((m) => m.key === selectedTtsKey) ?? null,
    [ttsModels, selectedTtsKey],
  )

  const loadTtsOptions = useCallback(async (fetchRemote = false) => {
    const revision = ++ttsLoadRevision.current
    setRefreshingTts(true)
    try {
      const res = await listTtsOptions(fetchRemote)
      if (revision !== ttsLoadRevision.current) return
      setTtsModels(res.models)
      setTtsNotice(res.edge_disabled_reason ?? null)
      // Only initialize once. Keep an unavailable choice unselected until the user explicitly replaces it.
      if (!ttsSelectionRef.current) {
        const def = res.models.find(m => m.key === res.default_key) ?? res.models[0]
        if (def) {
          ttsSelectionRef.current = def.key
          setSelectedTtsKey(def.key)
          if (def.voices[0]) {
            setHostVoice(def.voices[0].id)
            setGuestVoice((def.voices[1] ?? def.voices[0]).id)
          }
        }
      }
    } catch {
      if (revision !== ttsLoadRevision.current) return
      setTtsModels([])
      setTtsNotice("无法加载语音模型，请刷新后重试。")
    } finally {
      if (revision === ttsLoadRevision.current) setRefreshingTts(false)
    }
  }, [])

  useEffect(() => {
    void loadTtsOptions(false)
    const onHubChanged = () => {
      void loadTtsOptions(false)
    }
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, onHubChanged)
    return () => {
      ttsLoadRevision.current++
      window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, onHubChanged)
    }
  }, [loadTtsOptions])

  const handleSelectTtsModel = (nextKey: string) => {
    ttsSelectionRef.current = nextKey
    setSelectedTtsKey(nextKey)
    const found = ttsModels.find((m) => m.key === nextKey)
    if (!found) return
    if (found.voices[0]) setHostVoice(found.voices[0].id)
    if (found.voices[1]) setGuestVoice(found.voices[1].id)
    else if (found.voices[0]) setGuestVoice(found.voices[0].id)
    setTtsSpeed((prev) => Math.max(found.speed_min, Math.min(found.speed_max, prev)))
  }

  const previewSeqRef = useRef(0)
  const loadAudiosSeqRef = useRef(0)
  const lastRefreshNonceRef = useRef(refreshNonce)
  const activeNotebookIdRef = useRef(notebookId)
  activeNotebookIdRef.current = notebookId

  const stopPreviewAudio = useCallback(() => {
    previewSeqRef.current += 1
    if (previewAudioRef.current) {
      previewAudioRef.current.pause()
      previewAudioRef.current.src = ""
      previewAudioRef.current = null
    }
    if (previewObjectUrlRef.current) {
      URL.revokeObjectURL(previewObjectUrlRef.current)
      previewObjectUrlRef.current = null
    }
    setPlayingPreviewSlot(null)
  }, [])

  useEffect(() => () => stopPreviewAudio(), [stopPreviewAudio])

  const handlePreviewVoice = async (slot: "host" | "guest") => {
    if (playingPreviewSlot === slot) {
      stopPreviewAudio()
      return
    }
    const model = selectedTtsModel
    if (!model) return
    stopPreviewAudio()
    const seq = ++previewSeqRef.current
    const voice = slot === "guest" ? guestVoice : hostVoice
    setPreviewingSlot(slot)
    setError(null)
    try {
      const blob = await previewTtsVoiceBlob({
        engine: model.engine,
        provider_id: model.provider_id,
        model_id: model.model_id,
        voice,
        speed: ttsSpeed,
      })
      if (seq !== previewSeqRef.current) return
      const url = URL.createObjectURL(blob)
      previewObjectUrlRef.current = url
      const el = new Audio()
      el.preload = "auto"
      el.src = url
      previewAudioRef.current = el
      el.onended = () => stopPreviewAudio()
      el.onerror = () => {
        stopPreviewAudio()
        setError("浏览器无法解码该试听音频，请刷新页面或切换其他音色重试。")
      }
      setPlayingPreviewSlot(slot)
      await el.play()
    } catch (err) {
      if (seq !== previewSeqRef.current) return
      stopPreviewAudio()
      setError(err instanceof Error ? err.message : "试听失败")
    } finally {
      if (seq === previewSeqRef.current) setPreviewingSlot(null)
    }
  }

  const loadAudios = useCallback(
    async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
      const seq = ++loadAudiosSeqRef.current
      const targetNb = notebookId
      const cached = audioCache.get(targetNb)
      if (!opts?.silent) {
        if (cached) {
          setItems(cached)
          setLoading(false)
        } else {
          setItems([])
          setLoading(true)
        }
      }
      setError(null)
      try {
        const list = await listAudioOverviews(targetNb)
        audioCache.set(targetNb, list)
        if (seq !== loadAudiosSeqRef.current || activeNotebookIdRef.current !== targetNb) return
        setItems(list)
        if (list.length > 0) {
          if (opts?.forceCreate) {
            setActiveId((prev) => (prev && list.some((a) => a.id === prev) ? prev : list[0].id))
            setCreatingMode(true)
          } else if (opts?.preferId && list.some((a) => a.id === opts.preferId)) {
            setActiveId(opts.preferId)
            setCreatingMode(false)
          } else {
            setActiveId((prev) => (prev && list.some((a) => a.id === prev) ? prev : list[0].id))
            if (!opts?.silent && focusMode !== "create") setCreatingMode(false)
          }
        } else {
          setActiveId(null)
          setCreatingMode(true)
        }
      } catch (err) {
        if (seq !== loadAudiosSeqRef.current || activeNotebookIdRef.current !== targetNb) return
        setError(err instanceof Error ? err.message : "加载音频概览失败")
      } finally {
        if (seq === loadAudiosSeqRef.current && activeNotebookIdRef.current === targetNb) {
          setLoading(false)
        }
      }
    },
    [notebookId, focusMode],
  )

  useEffect(() => {
    void loadAudios({ preferId: focusAssetId, forceCreate: focusMode === "create" })
    return () => {
      loadAudiosSeqRef.current += 1
    }
  }, [loadAudios])

  useEffect(() => {
    if (refreshNonce > 0 && refreshNonce !== lastRefreshNonceRef.current) {
      lastRefreshNonceRef.current = refreshNonce
      void loadAudios({ silent: true, preferId: focusMode === "view" ? focusAssetId : null })
    }
  }, [refreshNonce, focusAssetId, focusMode, loadAudios])

  useEffect(() => {
    if (!focusNonce) return
    if (focusMode === "create") setCreatingMode(true)
    else if (focusMode === "view" && focusAssetId) {
      setActiveId(focusAssetId)
      setCreatingMode(false)
    }
  }, [focusMode, focusNonce, focusAssetId])

  const activeAudio = useMemo(
    () => items.find((a) => a.id === (focusAssetId ?? activeId)) ?? null,
    [items, activeId, focusAssetId],
  )

  useEffect(() => {
    if (focusAssetId && activeAudio) onTargetTitle?.(activeAudio.title)
  }, [focusAssetId, activeAudio, onTargetTitle])

  useEffect(() => {
    setPlaying(false)
    setCurrentTime(0)
    setDuration(activeAudio?.duration_seconds ?? 0)
  }, [activeAudio?.id, activeAudio?.duration_seconds])

  useEffect(() => {
    if (!activeAudio?.audio_url || creatingMode) {
      setAudioBlobUrl("")
      return
    }
    let cancelled = false
    let objectUrl = ""
    setAudioLoading(true)
    void fetchAudioOverviewBlob(activeAudio.audio_url)
      .then((blob) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(blob)
        setAudioBlobUrl(objectUrl)
      })
      .catch((err) => {
        if (!cancelled) {
          setAudioBlobUrl("")
          setError(err instanceof Error ? err.message : "加载音频文件失败")
        }
      })
      .finally(() => {
        if (!cancelled) setAudioLoading(false)
      })
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [activeAudio?.audio_url, creatingMode])

  const buildPayload = (confirmedTurns?: AudioScriptTurn[] | null) => ({
    title: title.trim() || undefined,
    source_ids: selectedSourceIds,
    format_mode: formatMode,
    style_tone: styleTone,
    target_minutes: targetMinutes,
    budget_tier: budgetTier,
    extra_prompt: extraPrompt.trim(),
    allow_free_generation: allowFreeGen,
    focus_weak_points: focusWeakPoints,
    confirmed_turns: confirmedTurns ?? undefined,
    ...modelSelection,
  })

  const synthesisPayload = (turns?: AudioScriptTurn[] | null) => ({
    ...buildPayload(turns),
    tts: selectedTtsModel ? {
      engine: selectedTtsModel.engine,
      provider_id: selectedTtsModel.provider_id,
      model_id: selectedTtsModel.model_id,
      host_voice: hostVoice,
      guest_voice: guestVoice,
      speed: ttsSpeed,
    } : undefined,
  })
  const selection = useForgeSelection({
    kind: "audio_overview", notebookId, modelMeta, modelSelection, modelsReady: modelAvailable && !!selectedTtsModel,
    selectedReadySources, selectedSourceIds, creatingMode, extraPrompt, allowFreeGen,
    rankingHint: [title.trim(), extraPrompt.trim()].filter(Boolean).join(" "),
    busy, setError, setNotice, budgetTier, setBudgetTier, disabled: reviewScriptFirst || !!scriptDraft,
    payload: synthesisPayload(scriptDraft),
  })

  const handlePreviewScript = async () => {
    if (!modelAvailable) return
    const applyPreview = beginPreview()
    setLoadingScript(true)
    setError(null)
    setNotice(null)
    try {
      const res = await previewAudioScript(notebookId, buildPayload(null))
      if (!applyPreview(res.turns)) {
        setNotice("你已修改或取消草稿，本次生成结果未应用。")
        return
      }
      if (res.title) setTitle(current => current.trim() ? current : res.title)
      setNotice("播客文稿已生成，可直接修改口吻或专有名词读音，确认后点击「合成完整音频」。")
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成播客文稿失败")
    } finally {
      setLoadingScript(false)
    }
  }

  const handleGenerate = async (confirmedTurns?: AudioScriptTurn[] | null) => {
    if (!selectedTtsModel) return
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const payload = selection.separate ? await selection.authorize() : synthesisPayload(confirmedTurns)
      if (!payload?.tts) return
      if (onStartForgeJob) {
        const displayTitle =
          title.trim() || `${notebookTitle} · ${formatMode === "duo_podcast" ? "双人播客" : "语音串讲"}`
        await onStartForgeJob("audio_overview", displayTitle, payload as unknown as Record<string, unknown>)
        // Retain reviewed text in the open editor if a later TTS request fails or is cancelled.
        if (!confirmedTurns) setTitle("")
        setNotice("已提交后台合成音频概览，可在右侧进度栏查看逐段合成进度。")
      } else {
        const created = await createAudioOverview(notebookId, { ...payload, tts: payload.tts })
        setItems((prev) => {
          const next = [created, ...prev]
          audioCache.set(notebookId, next)
          return next
        })
        setActiveId(created.id)
        setScriptDraft(null)
        setCreatingMode(false)
        setTitle("")
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成音频概览失败")
    } finally {
      setBusy(false)
    }
  }

  const handleDelete = async (audioId: string) => {
    setError(null)
    if (activeId === audioId && audioRef.current) {
      audioRef.current.pause()
    }
    try {
      await deleteAudioOverview(notebookId, audioId)
      setItems((prev) => {
        const next = prev.filter((a) => a.id !== audioId)
        audioCache.set(notebookId, next)
        if (activeId === audioId) {
          setActiveId(next[0]?.id ?? null)
          if (next.length === 0) setCreatingMode(true)
        }
        return next
      })
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除音频概览失败")
    }
  }

  const togglePlay = () => {
    const el = audioRef.current
    if (!el) return
    if (el.paused) {
      void el.play()
    } else {
      el.pause()
    }
  }

  const seekTo = (sec: number) => {
    const el = audioRef.current
    if (!el) return
    const clamped = Math.max(0, Math.min(duration || activeAudio?.duration_seconds || 0, sec))
    el.currentTime = clamped
    setCurrentTime(clamped)
    if (el.paused) {
      void el.play()
    }
  }

  const activeTurnIdx = useMemo(() => {
    if (!activeAudio || activeAudio.turns.length === 0) return -1
    for (let i = activeAudio.turns.length - 1; i >= 0; i--) {
      if (currentTime >= activeAudio.turns[i].start_sec - 0.08) return i
    }
    return 0
  }, [activeAudio, currentTime])

  return (
    <div className="sn-forge-view sn-audio-view" data-testid="forge-audio-view">
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-audio">
            <Headphones size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>音频概览</h2>
        </div>
        <div className="sn-forge-header-actions">
          {!focusAssetId && items.length > 0 && (
            <div className="sn-forge-asset-pills">
              {items.slice(0, 4).map((a) => (
                <button
                  key={a.id}
                  type="button"
                  className={`sn-forge-pill${!creatingMode && activeId === a.id ? " is-active" : ""}`}
                  onClick={() => {
                    if (onOpenItemInTab) {
                      onOpenItemInTab(a.id, a.title)
                      return
                    }
                    setActiveId(a.id)
                    setCreatingMode(false)
                  }}
                >
                  <span>{a.title}</span>
                  <span className="sn-mono sn-forge-pill-rev">{formatClock(a.duration_seconds)}</span>
                </button>
              ))}
            </div>
          )}
          <ReaderSlot group="new"><Button data-new-only={!activeAudio || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => (focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v))}
            data-testid="audio-new-toggle-btn"
          >
            <Plus size={13} />
            <span>{creatingMode && activeAudio ? "返回当前播客" : "新建播客"}</span>
          </Button></ReaderSlot>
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
        <div className="sn-forge-body"><DraftCardSkeleton rows={3} label="正在加载音频概览…" /></div>
      ) : creatingMode || !activeAudio ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card">
            <CreationPlan kind="audio" title={title || notebookTitle} summary={targetMinutes + " 分钟 · " + ttsSpeed + " 倍速"}>
              <p>{formatMode === "duo_podcast" ? "双人播客" : "单人串讲"}</p>
              {[hostVoice, ...(formatMode === "duo_podcast" ? [guestVoice] : [])].map((v,i) =>
                <p className="sn-plan-card" key={i}>{i ? "嘉宾" : "主持人"} · {selectedTtsModel?.voices.find(item => item.id === v)?.label || "待选音色"}</p>)}
              {scriptDraft ? scriptDraft.slice(0,4).map((t,i) => <p key={i}>{t.text}</p>) : <small>讲稿结构示意 · 引入 → 讲解 → 回顾</small>}
            </CreationPlan>
            <section className="sn-core-option sn-audio-models-option" data-testid="audio-tts-panel">
              <button
                type="button"
                className="sn-audio-models-summary"
                aria-expanded={modelsExpanded}
                data-testid="audio-models-toggle"
                onClick={() => setModelsExpanded((v) => !v)}
              >
                <span className="sn-audio-models-summary-title">
                  <Volume2 size={16} aria-hidden="true" />
                  <strong>脚本与配音模型</strong>
                </span>
                <span className="sn-audio-models-summary-meta">
                  <span>{selectedTtsModel?.display_name || "默认语音"}</span>
                  {modelsExpanded ? <ChevronUp size={15} aria-hidden="true" /> : <ChevronDown size={15} aria-hidden="true" />}
                </span>
              </button>
              <div className="sn-audio-models-body" hidden={!modelsExpanded}>
                <div className="sn-forge-field">
                  <span>脚本模型</span>
                  <ForgeModelPicker preferFastEffort disabled={busy} onChange={handleModelChange} />
                </div>
                <div className="sn-forge-field">
                  <span>配音模型</span>
                  <ForgeTtsModelPicker
                    models={ttsModels}
                    selectedKey={selectedTtsKey}
                    disabled={busy}
                    refreshing={refreshingTts}
                    onSelect={handleSelectTtsModel}
                    onRefresh={() => void loadTtsOptions(true)}
                  />
                  {ttsNotice && <small className="sn-forge-field-hint" role="status">{ttsNotice}</small>}
                  {ttsModels.length === 1 && ttsModels[0].engine === "edge_tts" && (
                    <small className="sn-forge-field-hint">
                      如需其他语音模型，请在「设置 → 模型与厂商」启用。
                    </small>
                  )}
                </div>
              </div>
            </section>
            <ForgeSourcePicker compact
                notebookId={notebookId}
                label="串讲依据来源"
                sources={sources}
                selectedSourceIds={selectedSourceIds}
                onChange={setSelectedSourceIds}
              />
            {selection.budget}
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>节目形式</h3>
                  <div className="sn-forge-seg">
                    <button
                      type="button"
                      className={formatMode === "duo_podcast" ? "is-active" : ""}
                      onClick={() => setFormatMode("duo_podcast")}
                      data-testid="audio-format-duo"
                    >
                      双人对话播客
                    </button>
                    <button
                      type="button"
                      className={formatMode === "solo_lecture" ? "is-active" : ""}
                      onClick={() => setFormatMode("solo_lecture")}
                      data-testid="audio-format-solo"
                    >
                      单人语音串讲
                    </button>
                  </div>
            </section>
            <section className="sn-core-option secondary">
            <h3><Settings2 size={17} aria-hidden="true"/>目标时长</h3>
                  <NumberStepper
                    value={targetMinutes}
                    onChange={setTargetMinutes}
                    min={1}
                    max={10}
                    step={1}
                    unit="分钟"
                    defaultValue={3}
                    ariaLabel="目标播客时长"
                  />
            </section>
            <CustomOptions error={error} preview={scriptDraft} tags={[!!title && "标题",styleTone!=="conversational" && "风格",ttsSpeed!==1 && "语速",allowFreeGen && "自由串讲",reviewScriptFirst && "先审稿",!!extraPrompt && "补充要求"]}>
              <div className="sn-forge-form-grid">

                <div className="sn-forge-field">
                  <span>{formatMode === "duo_podcast" ? "主讲人音色（晓晓）" : "主讲音色"}</span>
                  <div className="sn-audio-voice-row">
                    <SelectDropdown<string>
                      ariaLabel={formatMode === "duo_podcast" ? "主讲人音色" : "主讲音色"}
                      triggerTestId="audio-host-voice-select"
                      size="compact"
                      width="full"
                      options={(selectedTtsModel?.voices ?? []).map((v) => ({
                        value: v.id,
                        label: v.label,
                      }))}
                      value={hostVoice}
                      onChange={(val) => setHostVoice(val)}
                    />
                    <button
                      type="button"
                      className="sn-audio-preview-btn"
                      disabled={previewingSlot !== null || (!selectedTtsModel && playingPreviewSlot !== "host")}
                      onClick={() => void handlePreviewVoice("host")}
                      data-testid="audio-preview-host-btn"
                      title="试听 3 秒（自动本地缓存，重复点击零扣费）"
                    >
                      {previewingSlot === "host" ? (
                        <Loader2 size={13} className="sn-spin" />
                      ) : playingPreviewSlot === "host" ? (
                        <Pause size={13} />
                      ) : (
                        <Volume2 size={13} />
                      )}
                      <span>{playingPreviewSlot === "host" ? "停止" : "试听"}</span>
                    </button>
                  </div>
                </div>

                {formatMode === "duo_podcast" && (
                  <div className="sn-forge-field">
                    <span>追问搭档音色（云希）</span>
                    <div className="sn-audio-voice-row">
                      <SelectDropdown<string>
                        ariaLabel="追问搭档音色"
                        triggerTestId="audio-guest-voice-select"
                        size="compact"
                        width="full"
                        options={(selectedTtsModel?.voices ?? []).map((v) => ({
                          value: v.id,
                          label: v.label,
                        }))}
                        value={guestVoice}
                        onChange={(val) => setGuestVoice(val)}
                      />
                      <button
                        type="button"
                        className="sn-audio-preview-btn"
                        disabled={previewingSlot !== null || (!selectedTtsModel && playingPreviewSlot !== "guest")}
                        onClick={() => void handlePreviewVoice("guest")}
                        data-testid="audio-preview-guest-btn"
                        title="试听 3 秒（自动本地缓存）"
                      >
                        {previewingSlot === "guest" ? (
                          <Loader2 size={13} className="sn-spin" />
                        ) : playingPreviewSlot === "guest" ? (
                          <Pause size={13} />
                        ) : (
                          <Volume2 size={13} />
                        )}
                        <span>{playingPreviewSlot === "guest" ? "停止" : "试听"}</span>
                      </button>
                    </div>
                  </div>
                )}

                <label className="sn-forge-field" style={{ gridColumn: "1 / -1" }}>
                  <span>
                    合成语速：<strong className="sn-mono">{ttsSpeed.toFixed(2)}x</strong>
                    <small style={{ marginLeft: 8, opacity: 0.7 }}>
                      （当前模型支持 {(selectedTtsModel?.speed_min ?? 0.7).toFixed(2)}x – {(selectedTtsModel?.speed_max ?? 1.4).toFixed(2)}x）
                    </small>
                  </span>
                  <input
                    type="range"
                    min={selectedTtsModel?.speed_min ?? 0.7}
                    max={selectedTtsModel?.speed_max ?? 1.4}
                    step={0.05}
                    value={ttsSpeed}
                    onChange={(e) => setTtsSpeed(parseFloat(e.target.value))}
                    className="sn-audio-speed-range"
                  />
                </label>
              </div>
                <label className="sn-forge-field">
                  <span>播客标题（可选）</span>
                  <AutoGrowTextarea
                    className="sn-forge-input"
                    minRows={1}
                    maxRows={2}
                    allowNewlines={false}
                    placeholder={`${notebookTitle} · 双人播客精讲`}
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                  />
                </label>
                <div className="sn-forge-field">
                  <span>讲述风格</span>
                  <div className="sn-forge-seg">
                    {STYLE_TONE_OPTIONS.map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        className={styleTone === opt.value ? "is-active" : ""}
                        onClick={() => setStyleTone(opt.value)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                  <span className="sn-forge-field-hint">
                    {STYLE_TONE_OPTIONS.find((o) => o.value === styleTone)?.hint}
                  </span>
                </div>
            <div className="sn-forge-form-group">
              <div className="sn-forge-group-head">
                <h3 className="sn-forge-group-title">资料依据与文稿控制</h3>
              </div>

              <label className="sn-forge-switch-row">
                <span className="sn-forge-switch-copy">
                  <strong>自由串讲（不限课程资料）</strong>
                  <small>直接按标题与提示词创作播客</small>
                </span>
                <SettingSwitch
                  checked={allowFreeGen}
                  onChange={(e) => {
                    setAllowFreeGen(e.target.checked)
                    if (e.target.checked) setSelectedSourceIds([])
                  }}
                />
              </label>

              <label className="sn-forge-switch-row" data-testid="audio-review-script-toggle">
                <span className="sn-forge-switch-copy">
                  <strong>先审阅/微调文稿，再合成语音</strong>
                  <small>先生成可编辑逐字稿，确认满意后再合成 MP3</small>
                </span>
                <SettingSwitch
                  checked={reviewScriptFirst}
                  onChange={(e) => {
                    setReviewScriptFirst(e.target.checked)
                    if (!e.target.checked) setScriptDraft(null)
                  }}
                />
              </label>

              {scriptDraft && (
                <div className="sn-forge-blueprint-draft" data-testid="audio-script-draft">
                  <div className="sn-forge-blueprint-head">
                    <div className="sn-forge-blueprint-title-wrap">
                      <ListChecks size={15} />
                      <strong>播客逐字稿草案 · 共 {scriptDraft.length} 段</strong>
                    </div>
                    <button
                      type="button"
                      className="sn-forge-link-btn"
                      onClick={() => void handlePreviewScript()}
                      disabled={loadingScript || !modelAvailable}
                    >
                      <RefreshCw size={12} /> 重新写稿
                    </button>
                  </div>
                  <div className="sn-forge-blueprint-list">
                    {scriptDraft.map((turn, idx) => (
                      <div key={idx} className="sn-audio-draft-turn">
                        <span className={`sn-audio-speaker-tag is-${turn.speaker}`}>{turn.speaker_name}</span>
                        <textarea
                          rows={2}
                          className="sn-forge-textarea sn-audio-draft-input"
                          value={turn.text}
                          onChange={(e) =>
                            setScriptDraft((prev) =>
                              prev ? prev.map((x, i) => (i === idx ? { ...x, text: e.target.value } : x)) : prev,
                            )
                          }
                        />
                        <button
                          type="button"
                          className="sn-forge-icon-btn"
                          disabled={scriptDraft.length <= 1}
                          onClick={() =>
                            setScriptDraft((prev) =>
                              prev ? prev.filter((_, i) => i !== idx).map((x, i) => ({ ...x, index: i })) : prev,
                            )
                          }
                        >
                          <Trash2 size={13} />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <label className="sn-forge-field">
                <span>补充要求（可选）</span>
                <textarea
                  rows={2}
                  className="sn-forge-textarea"
                  placeholder="例如：多聊几个考试最容易混的概念，语气温柔幽默一点…"
                  value={extraPrompt}
                  onChange={(e) => setExtraPrompt(e.target.value)}
                />
              </label>
            </div>
            </CustomOptions>
            {reviewScriptFirst || scriptDraft ? <small>先审稿采用本地匹配，确认后仅将文稿送往配音端。</small> : selection.controls}
            <small>合成音频时，配音端（{selectedTtsModel?.display_name || "待选择"}）接收文稿与语音设置，可能单独计费。</small>
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelAvailable}>{targetMinutes + " 分钟 · " + ttsSpeed + " 倍速"}</PlanSummary>
              <Button
                type="button"
                variant="default"
                disabled={!selection.canSubmit || busy || loadingScript || (!scriptDraft && !modelAvailable) || (!draftingOnly && !selectedTtsModel)}
                onClick={() => {
                  if (draftingOnly) {
                    void handlePreviewScript()
                  } else {
                    void handleGenerate(scriptDraft)
                  }
                }}
                data-testid="audio-generate-btn"
              >
                <Sparkles size={14} />
                <span>
                  {loadingScript
                    ? "正在撰写口语播客稿…"
                    : busy
                      ? "正在合成音频…"
                      : draftingOnly
                        ? "先生成播客文稿"
                        : scriptDraft
                          ? "确认文稿并合成音频"
                          : "一键生成音频概览"}
                </span>
              </Button>
            </div>
          </div>
        </div>
      ) : (
        <div className="sn-forge-body sn-audio-player-body">
          <ReaderSlot group="manage"><div className="sn-forge-paper-meta">
            <div className="sn-forge-paper-badges">
              <Badge variant="accent">{activeAudio.title}</Badge>
              <Badge variant="secondary">
                {activeAudio.format_mode === "duo_podcast" ? "双人播客" : "单人串讲"}
              </Badge>
              <Badge variant="outline" className="sn-mono">
                {formatClock(duration || activeAudio.duration_seconds)}
              </Badge>
              {typeof activeAudio.meta.tts_label === "string" && (
                <Badge variant="outline">{activeAudio.meta.tts_label}</Badge>
              )}
            </div>
            <div className="sn-forge-paper-ops">
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={downloadingMp3 || activeAudio.status !== "ready" || !activeAudio.audio_url}
                onClick={() => {
                  setDownloadingMp3(true)
                  setError(null)
                  void downloadForgeFileBlob(
                    audioOverviewDownloadUrl(notebookId, activeAudio.id),
                    `${activeAudio.title || "podcast"}.mp3`,
                  )
                    .catch((err) => setError(err instanceof Error ? err.message : "下载 MP3 失败"))
                    .finally(() => setDownloadingMp3(false))
                }}
              >
                {downloadingMp3 ? <Loader2 size={13} className="sn-spin" /> : <Download size={13} />}
                <span>{downloadingMp3 ? "下载中…" : "下载 MP3"}</span>
              </Button>
              <ReaderSlot group="manage"><ReaderDelete key={activeAudio.id} title={activeAudio.title} remove={() => void handleDelete(activeAudio.id)}>{request=>(
<button
                type="button"
                aria-label="删除音频概览"
                className="sn-forge-icon-btn is-danger"
                onClick={request}
              >
                <Trash2 size={14} />
              </button>
)}</ReaderDelete></ReaderSlot>
            </div>
          </div></ReaderSlot>

          <div className="sn-audio-player-card" data-testid="audio-player-card">
            {(activeAudio.status !== "ready" || !activeAudio.audio_url) ? (
              <div className="sn-forge-error" role="alert" data-testid="audio-integrity-error">
                {typeof activeAudio.meta.audio_integrity_message === "string" && activeAudio.meta.audio_integrity_message
                  ? activeAudio.meta.audio_integrity_message
                  : "音频文件缺失或已损坏，当前无法播放（同步文稿已保留），请重新合成。"}
              </div>
            ) : (
              <>
            <audio
              ref={audioRef}
              src={audioBlobUrl || undefined}
              preload="auto"
              onPlay={() => setPlaying(true)}
              onPause={() => setPlaying(false)}
              onEnded={() => setPlaying(false)}
              onError={() => {
                if (audioBlobUrl) setError("播客音频解码失败，请点击下载或重试。")
              }}
              onLoadedMetadata={(e) => {
                const d = e.currentTarget.duration
                if (Number.isFinite(d) && d > 0) setDuration(d)
                e.currentTarget.playbackRate = playbackRate
              }}
              onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
            />
            {audioLoading && (
              <div className="sn-forge-notice" style={{ marginBottom: 8 }}>
                正在缓冲音频…
              </div>
            )}
            <div className="sn-audio-controls-row">
              <button
                type="button"
                className="sn-audio-skip-btn"
                onClick={() => seekTo(currentTime - 15)}
                title="快退 15 秒"
              >
                <RotateCcw size={15} />
              </button>
              <button
                type="button"
                className="sn-audio-play-btn"
                onClick={togglePlay}
                data-testid="audio-play-toggle"
                aria-label={playing ? "暂停" : "播放"}
              >
                {playing ? <Pause size={18} /> : <Play size={18} />}
              </button>
              <button
                type="button"
                className="sn-audio-skip-btn"
                onClick={() => seekTo(currentTime + 15)}
                title="快进 15 秒"
              >
                <RotateCw size={15} />
              </button>

              <div className="sn-audio-scrub-wrap">
                <input
                  type="range"
                  min={0}
                  max={Math.max(1, duration || activeAudio.duration_seconds)}
                  step={0.1}
                  value={Math.min(currentTime, Math.max(1, duration || activeAudio.duration_seconds))}
                  onChange={(e) => seekTo(parseFloat(e.target.value))}
                  aria-label="播放进度"
                />
                <div className="sn-audio-time-row sn-mono">
                  <span>{formatClock(currentTime)}</span>
                  <span>{formatClock(duration || activeAudio.duration_seconds)}</span>
                </div>
              </div>

              <button
                type="button"
                className="sn-audio-rate-btn sn-mono"
                onClick={() => {
                  const idx = PLAYBACK_RATES.indexOf(playbackRate as (typeof PLAYBACK_RATES)[number])
                  const next = PLAYBACK_RATES[(idx + 1) % PLAYBACK_RATES.length]
                  setPlaybackRate(next)
                  if (audioRef.current) audioRef.current.playbackRate = next
                }}
                title="切换播放倍速"
              >
                {playbackRate}x
              </button>
            </div>
              </>
            )}
          </div>

          <div className="sn-audio-transcript" data-testid="audio-transcript-list">
            <h3 className="sn-audio-transcript-title">同步文稿（点击任意一句跳转播放）</h3>
            <div className="sn-audio-turns-list">
              {activeAudio.turns.map((turn, idx) => (
                <button
                  key={turn.index}
                  type="button"
                  className={`sn-audio-turn-card is-${turn.speaker}${idx === activeTurnIdx ? " is-playing" : ""}`}
                  onClick={() => seekTo(turn.start_sec)}
                >
                  <div className="sn-audio-turn-meta">
                    <span className={`sn-audio-speaker-tag is-${turn.speaker}`}>{turn.speaker_name}</span>
                    <span className="sn-mono sn-audio-turn-ts">{formatClock(turn.start_sec)}</span>
                  </div>
                  <p className="sn-audio-turn-text">{turn.text}</p>
                </button>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
