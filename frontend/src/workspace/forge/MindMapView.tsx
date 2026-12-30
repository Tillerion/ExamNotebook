import { CustomOptions } from "./CustomOptions"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { LayoutTemplate } from "lucide-react"
import { saveBlob } from "../../cloud/Media"
import { mindMapImage } from "./mindMapImage"
import { HotPreview } from "../HotPreview"
import {ReaderSlot} from "../ReaderBar"
import {ActionPanel} from "../TouchOptions"
import {storageKey} from "../../cloud/client"
import { useTouchWorkspace } from "../ReaderBar"
import { usePaneActive } from "./paneActive"
import { ChatSheet } from "../journal/ChatSheet"
import { SafeMarkdownContent as OutlineMarkdown } from "../markdown"
import { SelectDropdown, SettingSwitch } from "../components"
import { CreationPlan, PlanSummary } from "./CreationPlan"
import { useReadingPalette } from "../readingPalette"
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import "katex/dist/katex.min.css"
import type { SimpleMindMapInstance } from "simple-mind-map"
import {
  BookPlus,
  Brain,
  ChevronDown,
  Download,
  Ellipsis,
  Maximize2,
  MessageSquare,
  Plus,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
  ZoomIn,
  ZoomOut,
} from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { SafePlainMathContent } from "../markdown"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import { ForgeHandoffBanner, type ForgeLaunchIntent } from "./forgeLaunchIntent"
import { useForgeSelection } from "./ForgeSelection"
import { ForgeModelPicker, type ForgeModelPickerMeta } from "./ForgeModelPicker"
import { PublishForgeSourceDialog } from "./PublishForgeSourceButton"
import { ForgeSourcePicker, useForgeSourceSelection } from "./ForgeSourcePicker"
import { useForgeContentZoom } from "./useForgeContentZoom"
import {
  createFlashcard,
  createMindMap,
  deleteMindMap,
  FORGE_DIFFICULTY_OPTIONS,
  listMindMaps,
  refineMindMap,
  isActiveForgeJob,
  type ForgeJob,
  type ForgeAsset,
  type ForgeJobKind,
  type ForgeModelSelection,
} from "./forgeApi"
import {
  buildSimpleMindMapThemeConfig,
  loadMindMapPrefs,
  markdownToSimpleMindMapTree,
  MINDMAP_LAYOUT_OPTIONS,
  MINDMAP_STYLE_OPTIONS,
  saveMindMapPrefs,
  stripRichTextForXMind,
  XMIND_RAINBOW_COLORS,
  type MindMapLayoutId,
  type MindMapStyleMode,
} from "./simpleMindMapAdapter"
import { HeaderFold } from "../HeaderFold"
import { prepareLabels, anchorBranches, mapTextWidth, keepMapVisible } from "./mapGeometry"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import "./forge.css"

let mindMapLoaderPromise: Promise<typeof import("simple-mind-map").default> | null = null

async function loadSimpleMindMapEngine() {
  if (!mindMapLoaderPromise) {
    mindMapLoaderPromise = Promise.all([
      import("simple-mind-map"),
      import("simple-mind-map/src/plugins/TouchEvent.js"),
      import("simple-mind-map/src/plugins/RainbowLines.js"),
    ]).then(([mmMod, touch, rainbowMod]) => {
      const MindMap = mmMod.default
      // The stock plugin listens on window, including unrelated split panes.
      class LocalTouch extends touch.default {
        declare cleanup: AbortController
        bindEvent(){
          this.cleanup=new AbortController()
          const host=this.mindMap.el
          const handlers={touchstart:this.onTouchstart,touchmove:this.onTouchmove,
            touchend:this.onTouchend,touchcancel:this.onTouchend}
          for(const [name,fn] of Object.entries(handlers)){
            host.addEventListener(name,event=>{
              event.stopPropagation()
              const e=event as TouchEvent
              if(Array.from(e.touches).every(t=>host.contains(t.target as Node)))fn.call(this,e)
            },{signal:this.cleanup.signal,passive:false})
          }
        }
        unBindEvent(){ this.cleanup.abort() }
      }
      MindMap.usePlugin(LocalTouch).usePlugin(rainbowMod.default)
      return MindMap
    }).catch(error=>{mindMapLoaderPromise=null;throw error})
  }
  return mindMapLoaderPromise
}

const mindMapsMemoryCache = new Map<string, ForgeAsset[]>()
const VALID_LAYOUT_IDS = new Set<string>(MINDMAP_LAYOUT_OPTIONS.map((o) => o.id))
const NARROW_CANVAS_BREAKPOINT_PX = 640
const MIN_READABLE_NARROW_SCALE = 0.72
const TARGET_NARROW_READABLE_SCALE = 0.84

interface SimpleMindMapInternals extends SimpleMindMapInstance {
  width?: number
  height?: number
  renderer?: {
    root?: unknown
    moveNodeToCenter?: (node: unknown, resetScale?: boolean) => void
    renderTimer?: number | null
    emitNodeActiveEventTimer?: number | null
    renderCallbackList?: Array<() => void>
    hasWaitRendering?: boolean
  }
}

export function isMindMapContainerMeasurable(el: HTMLElement | null): el is HTMLElement {
  if (!el || !el.isConnected) return false
  if (el.clientWidth <= 0 || el.clientHeight <= 0) return false
  if (el.getClientRects().length === 0) return false
  if (el.closest("[hidden], [inert], [aria-hidden='true']") !== null) return false
  if (typeof window !== "undefined" && typeof window.getComputedStyle === "function") {
    const style = window.getComputedStyle(el)
    if (style.display === "none" || style.visibility === "hidden") return false
  }
  return true
}

export function hasMeasurableSvgDraw(container: HTMLElement | null): boolean {
  if (!container || !container.isConnected) return false
  const drawGroup = container.querySelector<SVGGElement>("svg .smm-container")
  if (!drawGroup || !drawGroup.isConnected) return false
  if (typeof drawGroup.getScreenCTM === "function" && !drawGroup.getScreenCTM()) return false
  const rect = drawGroup.getBoundingClientRect()
  return rect.width > 0 && rect.height > 0
}

function observeAncestorVisibility(container: HTMLElement, onChange: () => void): () => void {
  if (typeof MutationObserver === "undefined") return () => {}
  const observer = new MutationObserver(onChange)
  const options: MutationObserverInit = {
    attributes: true,
    attributeFilter: ["hidden", "inert", "aria-hidden", "data-mobile-pane", "data-layout", "class", "style"],
  }
  let node: HTMLElement | null = container
  while (node && node !== document.documentElement) {
    observer.observe(node, options)
    node = node.parentElement
  }
  return () => observer.disconnect()
}

export interface MindMapViewProps {
  notebookId: string
  notebookTitle: string
  defaultDifficulty?: ForgeDifficulty
  refreshNonce?: number
  focusMode?: "create" | "view"
  focusAssetId?: string | null
  focusNonce?: number
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onOpenItemInTab?: (assetId: string, title?: string) => void
  onForgeDataChanged?: () => void
  onOpenSource?: (sourceId: string) => void
  forgeJobs?: readonly ForgeJob[]
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<void>
  onAskTutor?: (prompt: string) => void
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

function safeFilename(title: string): string {
  return title.replace(/[\\/:*?"<>|]/g, "_").trim() || "思维导图"
}

export function MindMapView({
  notebookId,
  notebookTitle,
  defaultDifficulty = "default",
  refreshNonce = 0,
  focusMode = "view",
  focusAssetId = null,
  focusNonce = 0,
  onTargetTitle,
  onOpenCreate,
  onOpenItemInTab,
  onForgeDataChanged,
  onOpenSource,
  onStartForgeJob,
  forgeJobs,
  onAskTutor,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: MindMapViewProps) {
  const cacheKey=storageKey(JSON.stringify([notebookId,focusMode==="view"?focusAssetId:null]))
  const cachedInit = mindMapsMemoryCache.get(cacheKey)
  const loadToken=useRef(0)
  const prefetch=useRef<ReturnType<typeof loadSimpleMindMapEngine>|null>(null)
  const [maps, setMaps] = useState<ForgeAsset[]>(() => cachedInit ?? [])
  const [activeId, setActiveId] = useState<string | null>(() => {
    if (focusAssetId && cachedInit?.some((m) => m.id === focusAssetId)) return focusAssetId
    return cachedInit?.[0]?.id ?? null
  })
  const [creatingMode, setCreatingMode] = useState(() => focusMode === "create")
  const [loading, setLoading] = useState(() => !cachedInit)
  const [busy, setBusy] = useState(false)
  const [submittingRefine, setRefining] = useState(false)
  const [exportingKind, setExportingKind] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [savingCard, setSavingCard] = useState(false)
  const [interact,setInteract]=useState(false)
  useEffect(()=>{
    if(!interact)return
    const escape=(e:KeyboardEvent)=>{if(e.key==="Escape")setInteract(false)}
    window.addEventListener("keydown",escape)
    return ()=>window.removeEventListener("keydown",escape)
  },[interact])
  const [outlineOpen,setOutlineOpen]=useState(false)
  const [selectedNodeText, setSelectedNodeText] = useState<string | null>(null)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelMeta, setModelMeta] = useState<ForgeModelPickerMeta>({ available: false, label: "" })
  const [budgetTier, setBudgetTier] = useState<"standard" | "extended">("standard")
  const { available: modelAvailable } = modelMeta

  // XMind-style layout & visual style preferences (persisted locally)
  const initialPrefs = useMemo(() => loadMindMapPrefs(), [])
  const [layout, setLayout] = useState<MindMapLayoutId>(initialPrefs.layout)
  const [styleMode, setStyleMode] = useState<MindMapStyleMode>(initialPrefs.styleMode)

  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: ForgeModelPickerMeta) => {
      setModelSelection(sel)
      setModelMeta(meta)
    },
    [],
  )

  const lastConsumedIntentNonce = useRef<number>(0)
  useEffect(() => {
    if (!launchIntent || launchIntent.target !== "mindmap") return
    if (focusAssetId || focusMode === "view") return
    if (lastConsumedIntentNonce.current === launchIntent.nonce) return
    lastConsumedIntentNonce.current = launchIntent.nonce
    setTitle(`${launchIntent.topic} · 专题知识导图`)
    setExtraPrompt(launchIntent.extraPrompt)
    setCreatingMode(true)
  }, [launchIntent, focusAssetId, focusMode])

  const paneActive = usePaneActive()
  const touchWorkspace = useTouchWorkspace()
  const containerRef = useRef<HTMLDivElement | null>(null)
  const mmRef = useRef<SimpleMindMapInternals | null>(null)
  const exportMenuWrapRef = useRef<HTMLDivElement | null>(null)
  const moreMenuWrapRef = useRef<HTMLDivElement | null>(null)
  const exportTriggerRef = useRef<HTMLButtonElement | null>(null)
  const moreTriggerRef = useRef<HTMLButtonElement | null>(null)
  const [exportMenuOpen, setExportMenuOpen] = useState(false)
  const [moreMenuOpen, setMoreMenuOpen] = useState(false)
  const [publishOpen, setPublishOpen] = useState(false)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)
  const [narrowZoomHint, setNarrowZoomHint] = useState(false)
  const { contentZoomStyle } = useForgeContentZoom({
    isActive: () => Boolean(mmRef.current && !creatingMode && isMindMapContainerMeasurable(containerRef.current)),
    zoomIn: () => mmRef.current?.view.enlarge(),
    zoomOut: () => mmRef.current?.view.narrow(),
    reset: () => {
      mmRef.current?.view.fit(undefined, false, 24)
      setNarrowZoomHint(false)
    },
    getScale: () => {
      const s = mmRef.current?.view.scale
      return typeof s === "number" && Number.isFinite(s) && s > 0 ? s : 1
    },
    setScale: (targetScale) => {
      if (mmRef.current?.view.setScale) {
        mmRef.current.view.setScale(targetScale)
      }
    },
  })

  const { sources, selectedSourceIds, setSelectedSourceIds } = useForgeSourceSelection(notebookId)
  const [title, setTitle] = useState("")
  const [difficulty, setDifficulty] = useState<ForgeDifficulty>(defaultDifficulty)
  const selectedReadySources = sources.filter(source => selectedSourceIds.includes(source.id))
  const [extraPrompt, setExtraPrompt] = useState("")
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [refineText, setRefineText] = useState("")

  useEffect(() => {
    saveMindMapPrefs({ layout, styleMode })
  }, [layout, styleMode])

  useEffect(() => {
    setDifficulty(defaultDifficulty)
  }, [defaultDifficulty, notebookId])

  const activeRead = useRef<AbortController | null>(null)
  const [readCancelled,setReadCancelled]=useState(false)
  const load = useCallback(
    async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
      const token=++loadToken.current
      activeRead.current?.abort()
      const controller = new AbortController()
      activeRead.current=controller
      setReadCancelled(false)
      if(!opts?.silent) setLoading(true)
      setError(null)
      try {
        const list = await listMindMaps(notebookId,opts?.preferId,controller.signal)
        if(token!==loadToken.current)return
        if(mindMapsMemoryCache.size>=6)mindMapsMemoryCache.clear()
        mindMapsMemoryCache.set(cacheKey, list)
        setMaps(prev=>prev.length===list.length && list.every((map,i)=>prev[i].id===map.id &&
          prev[i].revision===map.revision && prev[i].updated_at===map.updated_at) ? prev : list)
        if (list.length > 0) {
          const targetId = opts?.preferId
          if (opts?.forceCreate) {
            setActiveId((prev) => (prev && list.some((m) => m.id === prev) ? prev : list[0].id))
            setCreatingMode(true)
          } else if (targetId && list.some((m) => m.id === targetId)) {
            setActiveId(targetId)
            setCreatingMode(false)
          } else {
            setActiveId((prev) => (prev && list.some((m) => m.id === prev) ? prev : list[0].id))
            if (!opts?.silent) setCreatingMode(false)
          }
        } else {
          setActiveId(null)
          setCreatingMode(true)
        }
      } catch (err) {
        if(token===loadToken.current)setError(err instanceof Error ? err.message : "加载思维导图失败")
      } finally {
        if(token===loadToken.current)setLoading(false)
      }
    },
    [notebookId,cacheKey],
  )

  const pausedRead = touchWorkspace && !paneActive && focusMode==="view"
  useEffect(() => {
    if(pausedRead)return
    if(focusMode==="view"){
      prefetch.current=loadSimpleMindMapEngine()
      void prefetch.current.catch(()=>{})
    }
    void load({
      silent: mindMapsMemoryCache.has(cacheKey),
      preferId: focusMode === "view" ? focusAssetId : null,
      forceCreate: focusMode === "create",
    })
    return ()=>{loadToken.current++;activeRead.current?.abort()}
  }, [load,cacheKey,focusMode,focusAssetId,refreshNonce,pausedRead])

  useEffect(() => {
    if (!focusNonce) return
    if (focusMode === "create") {
      setCreatingMode(true)
    } else if (focusMode === "view" && focusAssetId) {
      setActiveId(focusAssetId)
      setCreatingMode(false)
    }
  }, [focusMode, focusNonce, focusAssetId])

  const active = useMemo(
    () => maps.find((m) => m.id === (focusAssetId ?? activeId)) ?? null,
    [maps, activeId, focusAssetId],
  )
  useEffect(() => {
    if (focusAssetId && active) onTargetTitle?.(active.title)
  }, [focusAssetId, active, onTargetTitle])

  useEffect(() => {
    setSelectedNodeText(null)
  }, [active?.id, active?.revision, creatingMode])

  // Auto-apply saved layout & visual style when switching to an existing mind map
  useEffect(() => {
    if (!active || creatingMode) return
    const cfg = (active.config ?? {}) as Record<string, unknown>
    if (typeof cfg.layout === "string" && VALID_LAYOUT_IDS.has(cfg.layout)) {
      setLayout(cfg.layout as MindMapLayoutId)
    }
    if (cfg.style_mode === "card" || cfg.style_mode === "line") {
      setStyleMode(cfg.style_mode)
    }
  }, [active?.id, creatingMode])

  const palette = useReadingPalette()
  const isDarkTheme = palette.dark

  const fullTree = useMemo(() => {
    if (!active) return null
    return markdownToSimpleMindMapTree(
      active.content_markdown,
      active.title,
      styleMode,
      isDarkTheme,
      palette,
    )
  }, [active, styleMode, isDarkTheme, palette])

  const large=!!(touchWorkspace && active && active.content_markdown.split("\n").length>60)
  const currentTree=fullTree
  const [cancelled,setCancelled]=useState(false)
  useEffect(()=>setCancelled(false),[active,paneActive])
  const [renderedMap, setRenderedMap] = useState<{
    tree: typeof currentTree
    layout: MindMapLayoutId
  } | null>(null)
  const [attempt,retry]=useState(0)
  const [slow,setSlow]=useState(false)
  const camera=useRef<{tree:typeof currentTree,width:number,height:number,x:number,y:number,scale:number}|null>(null)
  const labelSizes = useRef(new Map<string,{width:number;height:number}>())
  const canExport = renderedMap?.tree === currentTree && renderedMap.layout === layout

  useEffect(() => {
    if (cancelled || !paneActive || !active || creatingMode || !containerRef.current || !currentTree) return
    const container = containerRef.current
    setSlow(false)
    const patience=window.setTimeout(()=>setSlow(true),4500)
    let disposed = false
    let remeasure:number|undefined
    const refreshLabels=()=>{ if(!disposed)retry(n=>n+1) }
    const invalidateFonts=()=>labelSizes.current.clear()
    let resizeObserver: ResizeObserver | null = null
    let waitSizeObserver: ResizeObserver | null = null
    let stopWaitVisibility: (() => void) | null = null
    let stopActiveVisibility: (() => void) | null = null
    let cancelWaitPromise: (() => void) | null = null
    let clearRevealRenderedListener: (() => void) | null = null
    let fitTimer: number | null = null
    let refitTimer: number | null = null
    let revealRaf: number | null = null

    const themeConfig:Record<string,unknown> = { ...buildSimpleMindMapThemeConfig(styleMode, layout, isDarkTheme), backgroundColor: palette.paper }
    if(touchWorkspace){
      for(const level of ["root","second","node"]){
        Object.assign(themeConfig[level] as object,{paddingX:8,paddingY:9,marginX:36})
      }
    }

    const waitForMeasurableBox = (): Promise<boolean> => {
      if (isMindMapContainerMeasurable(container)) {
        return Promise.resolve(true)
      }
      if (typeof ResizeObserver === "undefined" && typeof MutationObserver === "undefined") {
        return Promise.resolve(false)
      }
      return new Promise<boolean>((resolve) => {
        let settled = false
        const finish = (ok: boolean) => {
          if (settled) return
          settled = true
          waitSizeObserver?.disconnect()
          waitSizeObserver = null
          stopWaitVisibility?.()
          stopWaitVisibility = null
          cancelWaitPromise = null
          resolve(ok)
        }
        cancelWaitPromise = () => finish(false)
        const check = () => {
          if (disposed) {
            finish(false)
            return
          }
          if (isMindMapContainerMeasurable(container)) {
            finish(true)
          }
        }
        if (typeof ResizeObserver !== "undefined") {
          waitSizeObserver = new ResizeObserver(check)
          waitSizeObserver.observe(container)
        }
        stopWaitVisibility = observeAncestorVisibility(container, check)
      })
    }

    const frame=()=>new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()))
    // A cached map can start the synchronous font/layout pass in the
    // opening click. Let the reader bar paint first, while the engine loads.
    const readyForLayout = large
      ? frame().then(frame).then(() => !disposed && waitForMeasurableBox())
      : waitForMeasurableBox()
    void Promise.all([prefetch.current ?? loadSimpleMindMapEngine(), readyForLayout])
      .then(async ([MindMap, ready]) => {
        if (disposed || !ready || !container) return
        if (!isMindMapContainerMeasurable(container)) {
          void waitForMeasurableBox().then(visible=>{if(visible&&!disposed)retry(n=>n+1)})
          return
        }
        const measuredWidth=container.clientWidth
        const wrap=mapTextWidth(measuredWidth,touchWorkspace)
        const label = await prepareLabels(container,currentTree,touchWorkspace,labelSizes.current,layout)
        if(!disposed)document.fonts.addEventListener("loadingdone",invalidateFonts)
        // Yield between the two synchronous phases so Back and Cancel can
        // discard this layout before the engine starts building the SVG.
        if (large && !disposed) await frame().then(frame)
        if(disposed) return
        container.innerHTML = ""
        const mm = new MindMap({
          el: container,
          data: currentTree,
          isUseCustomNodeContent: true,
          customCreateNodeContent: label,
          layout,
          themeConfig,
          readonly: true,
          fit: false,
          alwaysShowExpandBtn: true,
          mousewheelAction: "zoom",
          enableFreeDrag: false,
          textAutoWrapWidth: wrap,
          rainbowLinesConfig: {
            open: true,
            colorsList: [palette.accent, ...XMIND_RAINBOW_COLORS],
          },
          exportPaddingX: 32,
          exportPaddingY: 32,
        }) as SimpleMindMapInternals
        mmRef.current = mm
        keepMapVisible(mm,container)
        anchorBranches(mm,container)

        const rawResize = mm.resize.bind(mm)
        const rawFit = mm.view.fit.bind(mm.view)
        let wasMeasurable = true
        let needsRevealRefit = false
        let lastWidth = container.clientWidth
        let lastHeight = container.clientHeight

        const cancelFitTimers = () => {
          if (fitTimer !== null) {
            window.clearTimeout(fitTimer)
            fitTimer = null
          }
          if (refitTimer !== null) {
            window.clearTimeout(refitTimer)
            refitTimer = null
          }
          if (revealRaf !== null) {
            window.cancelAnimationFrame(revealRaf)
            revealRaf = null
          }
        }

        const safeFitExplicitNow = (
          getRbox?: () => void,
          enlarge = false,
          fitPadding: number | undefined = 24,
        ) => {
          if (disposed || mmRef.current !== mm) return
          if (!isMindMapContainerMeasurable(container) || !hasMeasurableSvgDraw(container)) {
            needsRevealRefit = true
            return
          }
          rawFit(getRbox, enlarge, fitPadding)
        }

        const safeAutoFitNow = () => {
          if (disposed || mmRef.current !== mm) return
          if (!isMindMapContainerMeasurable(container) || !hasMeasurableSvgDraw(container)) {
            needsRevealRefit = true
            return
          }
          const isNarrow = container.clientWidth < NARROW_CANVAS_BREAKPOINT_PX
          rawFit(undefined, false, isNarrow ? 20 : 24)
          if (isNarrow && !touchWorkspace) {
            const fittedScale = mm.view.scale
            if (typeof fittedScale === "number" && Number.isFinite(fittedScale) && fittedScale < MIN_READABLE_NARROW_SCALE) {
              mm.view.setScale?.(TARGET_NARROW_READABLE_SCALE)
              if (mm.renderer?.root && typeof mm.renderer.moveNodeToCenter === "function") {
                mm.renderer.moveNodeToCenter(mm.renderer.root, false)
              }
              setNarrowZoomHint(true)
              return
            }
          }
          setNarrowZoomHint(false)
        }

        const safeResizeNow = () => {
          if (disposed || mmRef.current !== mm) return
          if (!isMindMapContainerMeasurable(container)) {
            needsRevealRefit = true
            return
          }
          rawResize()
        }

        mm.resize = safeResizeNow
        mm.view.fit = (getRbox, enlarge = false, fitPadding = 24) => {
          safeFitExplicitNow(getRbox, enlarge, fitPadding)
        }

        let onRevealRendered: (() => void) | null = null
        const detachRevealListener = () => {
          if (onRevealRendered) {
            mm.off("node_tree_render_end", onRevealRendered)
            onRevealRendered = null
          }
        }
        clearRevealRenderedListener = detachRevealListener

        // The engine creates an empty SVG before it finishes laying out the nodes.
        const onRendered = () => {
          if (disposed || mmRef.current !== mm) return
          if (!container.querySelector(".smm-node-container")?.childElementCount) return
          mm.off("node_tree_render_end", onRendered)
          window.clearTimeout(patience)
          setRenderedMap({ tree: currentTree, layout })
          if (!isMindMapContainerMeasurable(container)) {
            needsRevealRefit = true
            return
          }
          safeAutoFitNow()
          const prev=camera.current
          if(prev && prev.tree===currentTree && prev.width===container.clientWidth && prev.height===container.clientHeight){
            Object.assign(mm.view,{x:prev.x,y:prev.y,scale:prev.scale})
            mm.view.transform()
          }
        }
        mm.on("node_tree_render_end", onRendered)
        queueMicrotask(onRendered)
        mm.on("node_dblclick",node=>mm.renderer?.moveNodeToCenter?.(node,false))

        mm.on("node_click", (node: unknown) => {
          const n = node as { getData?: (key?: string) => unknown } | null
          const plain = n?.getData?.("plainText")
          const raw = n?.getData?.("text")
          const text =
            typeof plain === "string" && plain.trim()
              ? plain.trim()
              : typeof raw === "string"
                ? raw.replace(/<[^>]+>/g, "").trim()
                : ""
          if (!disposed && text) {
            setSelectedNodeText(text)
          }
        })

        if (!touchWorkspace) fitTimer = window.setTimeout(() => {
          fitTimer = null
          safeAutoFitNow()
        }, 80)

        const scheduleRefitAfterLayout = (delayMs: number) => {
          if (refitTimer !== null) window.clearTimeout(refitTimer)
          refitTimer = window.setTimeout(() => {
            refitTimer = null
            detachRevealListener()
            safeAutoFitNow()
          }, delayMs)
        }

        const syncVisibilityAndSize = () => {
          if (disposed || mmRef.current !== mm) return
          const measurable = isMindMapContainerMeasurable(container)
          if (!measurable) {
            wasMeasurable = false
            needsRevealRefit = true
            cancelFitTimers()
            detachRevealListener()
            return
          }

          const nextWidth = container.clientWidth
          const nextHeight = container.clientHeight
          const revealed = !wasMeasurable || needsRevealRefit
          const significantResize =
            Math.abs(nextWidth - lastWidth) > 24 || Math.abs(nextHeight - lastHeight) > 24
          const anyResize = nextWidth !== lastWidth || nextHeight !== lastHeight

          if (!revealed && !anyResize) return

          lastWidth = nextWidth
          lastHeight = nextHeight
          window.clearTimeout(remeasure)
          // Keep small viewport corrections from rebuilding the map after a manual reset.
          if(Math.abs(nextWidth-measuredWidth)>=40&&mapTextWidth(nextWidth,touchWorkspace)!==wrap)
            remeasure=window.setTimeout(refreshLabels,160)

          if (revealed) {
            wasMeasurable = true
            needsRevealRefit = false
            cancelFitTimers()
            revealRaf = window.requestAnimationFrame(() => {
              revealRaf = null
              if (disposed || mmRef.current !== mm || !isMindMapContainerMeasurable(container)) {
                needsRevealRefit = true
                return
              }
              const curWidth = container.clientWidth
              const curHeight = container.clientHeight
              lastWidth = curWidth
              lastHeight = curHeight
              const prevCanvasWidth = mm.width
              const prevCanvasHeight = mm.height
              safeResizeNow()
              if (prevCanvasWidth !== curWidth || prevCanvasHeight !== curHeight) {
                detachRevealListener()
                onRevealRendered = () => {
                  detachRevealListener()
                  if (refitTimer !== null) {
                    window.clearTimeout(refitTimer)
                    refitTimer = null
                  }
                  safeAutoFitNow()
                }
                mm.on("node_tree_render_end", onRevealRendered)
                scheduleRefitAfterLayout(120)
              } else {
                scheduleRefitAfterLayout(0)
              }
            })
            return
          }

          wasMeasurable = true
          safeResizeNow()
          if (touchWorkspace && anyResize) safeAutoFitNow()
          else if (significantResize) {
            scheduleRefitAfterLayout(120)
          }
        }

        if (typeof ResizeObserver !== "undefined") {
          resizeObserver = new ResizeObserver(syncVisibilityAndSize)
          resizeObserver.observe(container)
        }
        stopActiveVisibility = observeAncestorVisibility(container, syncVisibilityAndSize)
      })
      .catch((err) => {
        if (!disposed) {
          setError(err instanceof Error ? `思维导图引擎加载失败：${err.message}` : "思维导图引擎加载失败")
        }
      })

    return () => {
      disposed = true
      window.clearTimeout(remeasure)
      document.fonts.removeEventListener("loadingdone",invalidateFonts)
      window.clearTimeout(patience)
      const view=mmRef.current?.view
      if(view?.scale && hasMeasurableSvgDraw(container))camera.current={tree:currentTree,width:container.clientWidth,height:container.clientHeight,x:view.x,y:view.y,scale:view.scale}
      setRenderedMap(null)
      if (fitTimer !== null) window.clearTimeout(fitTimer)
      if (refitTimer !== null) window.clearTimeout(refitTimer)
      if (revealRaf !== null) window.cancelAnimationFrame(revealRaf)
      cancelWaitPromise?.()
      clearRevealRenderedListener?.()
      waitSizeObserver?.disconnect()
      stopWaitVisibility?.()
      resizeObserver?.disconnect()
      stopActiveVisibility?.()
      if (mmRef.current) {
        const internalMm = mmRef.current as SimpleMindMapInternals
        if (internalMm.renderer) {
          if (internalMm.renderer.renderTimer) {
            window.clearTimeout(internalMm.renderer.renderTimer)
            internalMm.renderer.renderTimer = null
          }
          if (internalMm.renderer.emitNodeActiveEventTimer) {
            window.clearTimeout(internalMm.renderer.emitNodeActiveEventTimer)
            internalMm.renderer.emitNodeActiveEventTimer = null
          }
          internalMm.renderer.renderCallbackList = []
          internalMm.renderer.hasWaitRendering = false
        }
        try {
          mmRef.current.destroy()
        } catch {
          // Ignore destroy errors during rapid unmount
        }
        mmRef.current = null
      }
      container.innerHTML = ""
    }
  }, [cancelled, touchWorkspace, attempt, paneActive, active, creatingMode, currentTree, layout, styleMode, isDarkTheme, palette])

  useEffect(() => {
    setExportMenuOpen(false)
    setMoreMenuOpen(false)
    setPublishOpen(false)
    setConfirmDeleteId(null)
    setNarrowZoomHint(false)
  }, [active?.id, creatingMode])

  useEffect(() => {
    if (!exportMenuOpen && !moreMenuOpen) return
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node
      if (exportMenuOpen && exportMenuWrapRef.current && !exportMenuWrapRef.current.contains(target)) {
        setExportMenuOpen(false)
      }
      if (moreMenuOpen && moreMenuWrapRef.current && !moreMenuWrapRef.current.contains(target)) {
        setMoreMenuOpen(false)
        setConfirmDeleteId(null)
      }
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return
      event.stopPropagation()
      if (exportMenuOpen) {
        setExportMenuOpen(false)
        exportTriggerRef.current?.focus()
      } else if (moreMenuOpen) {
        setMoreMenuOpen(false)
        setConfirmDeleteId(null)
        moreTriggerRef.current?.focus()
      }
    }
    document.addEventListener("mousedown", onPointerDown)
    document.addEventListener("keydown", onKeyDown, true)
    return () => {
      document.removeEventListener("mousedown", onPointerDown)
      document.removeEventListener("keydown", onKeyDown, true)
    }
  }, [exportMenuOpen, moreMenuOpen])

  const handleDropdownKeyDown = (
    event: React.KeyboardEvent<HTMLDivElement>,
    closeMenu: () => void,
    triggerRef: React.RefObject<HTMLButtonElement | null>,
  ) => {
    if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      closeMenu()
      triggerRef.current?.focus()
      return
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return
    const items = Array.from(
      event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'),
    )
    if (items.length === 0) return
    event.preventDefault()
    const idx = items.indexOf(document.activeElement as HTMLButtonElement)
    let nextIdx = 0
    if (event.key === "ArrowDown") nextIdx = idx < 0 ? 0 : (idx + 1) % items.length
    else if (event.key === "ArrowUp") nextIdx = idx <= 0 ? items.length - 1 : idx - 1
    else if (event.key === "End") nextIdx = items.length - 1
    items[nextIdx]?.focus()
  }

  const handleExplicitFit = () => {
    if (!mmRef.current || !isMindMapContainerMeasurable(containerRef.current)) return
    mmRef.current.resize()
    mmRef.current.view.fit(undefined, false, 24)
    setNarrowZoomHint(false)
  }

  const basePayload = {
    title: title.trim() || undefined,
    difficulty,
    layout,
    style_mode: styleMode,
    source_ids: selectedSourceIds,
    extra_prompt: extraPrompt.trim(),
    allow_free_generation: allowFreeGen,
    budget_tier: budgetTier,
    ...modelSelection,
  }
  const selection = useForgeSelection({
    kind: "mindmap", notebookId, modelMeta, modelSelection, modelsReady: modelAvailable,
    selectedReadySources, selectedSourceIds, creatingMode, extraPrompt, allowFreeGen,
    rankingHint: title.trim(),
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
        await onStartForgeJob(
          "mindmap",
          title.trim() || `${notebookTitle} · 交互思维导图`,
          payload as unknown as Record<string, unknown>,
        )
        setTitle("")
        onClearLaunchIntent?.()
        setNotice("已提交至后台制作，可在右侧 Forge 进度栏查看实时进度，完成后自动弹窗提醒。")
      } else {
        const created = await createMindMap(notebookId, payload)
        setMaps((prev) => [created, ...prev])
        setActiveId(created.id)
        onClearLaunchIntent?.()
        setCreatingMode(false)
        setTitle("")
        onForgeDataChanged?.()
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成思维导图失败")
    } finally {
      setBusy(false)
    }
  }

  const refineJob = forgeJobs?.find((job) => job.target_asset_id === active?.id && isActiveForgeJob(job))
  const refining = submittingRefine || Boolean(refineJob)

  const handleRefine = async () => {
    if (!active || refining || !modelAvailable || !refineText.trim()) return
    setRefining(true)
    setError(null)
    try {
      const payload = {
        base_revision: active.revision,
        instruction: refineText.trim(),
        ...modelSelection,
      }
      if (onStartForgeJob) {
        await onStartForgeJob("mindmap_refine", "", { ...payload, asset_id: active.id })
        setRefineText((draft) => (draft === refineText ? "" : draft))
        return
      }
      const updated = await refineMindMap(notebookId, active.id, payload)
      setMaps((prev) => prev.map((m) => (m.id === updated.id ? updated : m)))
      setRefineText((draft) => (draft === refineText ? "" : draft))
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "调整思维导图失败")
    } finally {
      setRefining(false)
    }
  }

  const handleDelete = async (id: string) => {
    try {
      await deleteMindMap(notebookId, id)
      setMaps((prev) => {
        const next = prev.filter((m) => m.id !== id)
        if (activeId === id) {
          setActiveId(next[0]?.id ?? null)
          if (next.length === 0) setCreatingMode(true)
        }
        return next
      })
      setConfirmDeleteId(null)
      setMoreMenuOpen(false)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败")
    }
  }

  const handleCreateCard = async () => {
    if (!active || !selectedNodeText || savingCard) return
    setError(null)
    setNotice(null)
    setSavingCard(true)
    try {
      await createFlashcard(notebookId, {
        card_type: "qa",
        front: "思维导图考点：" + selectedNodeText,
        back: "来自导图「" + active.title + "」，请结合课程原件梳理该节点要点。",
        source_citation: "思维导图「" + active.title + "」",
      })
      setNotice("已将节点「" + selectedNodeText + "」加入 FSRS 闪卡盒。")
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "制闪卡失败，请重试。")
    } finally {
      setSavingCard(false)
    }
  }

  const handleExportSvg = async () => {
    if (!canExport || !mmRef.current || !active) return
    setExportMenuOpen(false)
    setExportingKind("svg")
    setError(null)
    try {
      const instance=mmRef.current
      const plugin=await import("simple-mind-map/src/plugins/Export.js")
      if(mmRef.current!==instance)return
      if(!instance.doExport) instance.addPlugin(plugin.default)
      if(!mmRef.current.doExport)throw Error("导出插件不可用")
      // The selection/notice bars can move the canvas without triggering ResizeObserver.
      mmRef.current.resize()
      const dataUrl = await mmRef.current.doExport.svg(safeFilename(active.title))
      saveBlob(await mindMapImage(dataUrl, "svg"), `${safeFilename(active.title)}.svg`)
      setNotice("已发起保存高清 SVG 矢量思维导图。")
    } catch (err) {
      setError(err instanceof Error ? `导出 SVG 失败：${err.message}` : "导出 SVG 失败")
    } finally {
      setExportingKind(null)
    }
  }

  const handleExportPng = async () => {
    if (!canExport || !mmRef.current || !active) return
    setExportMenuOpen(false)
    setExportingKind("png")
    setError(null)
    try {
      const instance=mmRef.current
      const plugin=await import("simple-mind-map/src/plugins/Export.js")
      if(mmRef.current!==instance)return
      if(!instance.doExport) instance.addPlugin(plugin.default)
      if(!mmRef.current.doExport)throw Error("导出插件不可用")
      // The selection/notice bars can move the canvas without triggering ResizeObserver.
      mmRef.current.resize()
      const dataUrl = await mmRef.current.doExport.png(safeFilename(active.title), false)
      saveBlob(await mindMapImage(dataUrl, "png"), `${safeFilename(active.title)}.png`)
      setNotice("已发起保存高清 PNG 思维导图。")
    } catch (err) {
      setError(err instanceof Error ? `导出 PNG 失败：${err.message}` : "导出 PNG 失败，可改用「导出 SVG」。")
    } finally {
      setExportingKind(null)
    }
  }

  const handleExportXMind = async () => {
    if (!canExport || !mmRef.current || !active || !currentTree) return
    setExportMenuOpen(false)
    setExportingKind("xmind")
    setError(null)
    try {
      const instance=mmRef.current
      const plugin=await import("simple-mind-map/src/plugins/ExportXMind.js")
      if(mmRef.current!==instance)return
      if(!instance.doExportXMind) instance.addPlugin(plugin.default)
      if(!mmRef.current.doExportXMind)throw Error("导出插件不可用")
      const cleanTree = stripRichTextForXMind(fullTree ?? currentTree)
      const blob = await mmRef.current.doExportXMind.xmind(cleanTree, safeFilename(active.title))
      saveBlob(blob, `${safeFilename(active.title)}.xmind`)
      setNotice("已发起保存原生 .xmind 文件，可直接在 XMind 中打开继续编辑。")
    } catch (err) {
      setError(err instanceof Error ? `导出 XMind 失败：${err.message}` : "导出 XMind 失败")
    } finally {
      setExportingKind(null)
    }
  }

  return (
    <div className="sn-forge-view" data-testid="forge-mindmap-view">
      <ReaderSlot group="manage"><header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-mindmap">
            <Brain size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>交互思维导图</h2>
        </div>
        <div className="sn-forge-header-actions">
          {!focusAssetId && maps.length > 0 && (
            <div className="sn-forge-asset-pills">
              {maps.slice(0, 4).map((m) => (
                <button
                  key={m.id}
                  type="button"
                  className={`sn-forge-pill${!creatingMode && activeId === m.id ? " is-active" : ""}`}
                  onClick={() => {
                    if (onOpenItemInTab) {
                      onOpenItemInTab(m.id, m.title)
                      return
                    }
                    setActiveId(m.id)
                    setCreatingMode(false)
                    setSelectedNodeText(null)
                  }}
                >
                  <span>{m.title}</span>
                  <span className="sn-mono sn-forge-pill-rev">v{m.revision}</span>
                </button>
              ))}
            </div>
          )}
          <ReaderSlot group="new"><Button data-new-only={!active || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v)}
          >
            <Plus size={13} />
            <span>{creatingMode && active ? "返回导图" : "新建导图"}</span>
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

      {readCancelled ? (
        <div className="sn-forge-empty map-wait" role="status">已取消加载
          <button className="sn-btn" onClick={()=>void load({preferId:focusAssetId})}>重试</button>
        </div>
      ) : loading ? (
        <HotPreview course={notebookId} resource="forge/mindmaps"><div className="sn-forge-empty map-wait" role="status" aria-busy="true">正在加载思维导图…
          {touchWorkspace && focusMode==="view" && <button className="sn-btn" onClick={()=>{
            loadToken.current++
            activeRead.current?.abort()
            setReadCancelled(true)
            setLoading(false)
          }}>取消加载</button>}
        </div></HotPreview>
      ) : focusAssetId && !active ? (
        <div className="sn-forge-empty" role="status">此成果已移除或暂不可用。<button onClick={()=>void load({preferId:focusAssetId})}>重试</button></div>
      ) : creatingMode || !active ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card" style={contentZoomStyle}>
            <CreationPlan kind="map" title={title || notebookTitle} summary={MINDMAP_LAYOUT_OPTIONS.find(opt => opt.id === layout)?.label ?? "导图"}>
              <div className="sn-plan-branches">
                {sources.filter(s => selectedSourceIds.includes(s.id)).slice(0,4).map(s => <p key={s.id}>{s.filename}<small>└ 概念与分支</small></p>)}
                {!selectedSourceIds.length && <p>一级主题 → 二级概念 → 示例</p>}
              </div><small>{MINDMAP_LAYOUT_OPTIONS.find(o => o.id === layout)?.hint}</small>
            </CreationPlan>
            <ForgeModelPicker preferFastEffort disabled={busy} onChange={handleModelChange} />
            <ForgeSourcePicker compact
              notebookId={notebookId}
                label="导图依据来源"
              sources={sources}
              selectedSourceIds={selectedSourceIds}
              onChange={setSelectedSourceIds}
            />
            {selection.budget}
            <ForgeHandoffBanner
              intent={launchIntent}
              target="mindmap"
              description="已自动填入专题导图中心主题与展开要求"
              onBackToPath={onBackToPath}
              onClear={() => {
                setTitle("")
                setExtraPrompt("")
                onClearLaunchIntent?.()
              }}
            />
            <section className="sn-core-option">
            <h3><LayoutTemplate size={17} aria-hidden="true"/>导图设置</h3>
              <div className="sn-forge-form-grid">
                <div className="sn-forge-field">
                  <span>细化深度</span>
                  <SelectDropdown<ForgeDifficulty>
                    ariaLabel="细化深度"
                    width="full"
                    options={FORGE_DIFFICULTY_OPTIONS.map((opt) => ({
                      value: opt.value,
                      label: opt.label,
                      description: opt.hint,
                    }))}
                    value={difficulty}
                    onChange={(val) => setDifficulty(val)}
                  />
                </div>

                <div className="sn-forge-field">
                  <span>导图结构</span>
                  <SelectDropdown<MindMapLayoutId>
                    ariaLabel="导图结构"
                    triggerTestId="mindmap-create-layout-select"
                    width="full"
                    options={MINDMAP_LAYOUT_OPTIONS.map((opt) => ({
                      value: opt.id,
                      label: opt.label,
                      description: opt.hint,
                    }))}
                    value={layout}
                    onChange={(val) => setLayout(val)}
                  />
                  <span className="sn-forge-field-hint">
                    {MINDMAP_LAYOUT_OPTIONS.find((o) => o.id === layout)?.hint}
                  </span>
                </div>
              </div>
            </section>
            <CustomOptions error={error} tags={[!!title && "主题",styleMode!==initialPrefs.styleMode && "样式",allowFreeGen && "自由构建",!!extraPrompt && "补充要求"]}>
              <label className="sn-forge-field">
                <span>中心主题（可选）</span>
                <AutoGrowTextarea
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={2}
                  allowNewlines={false}
                  placeholder={`${notebookTitle} · 知识体系全景图`}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </label>
              <div className="sn-forge-field">
                <span>呈现样式</span>
                <div className="sn-forge-seg" data-testid="mindmap-create-style-toggle">
                  {MINDMAP_STYLE_OPTIONS.map((opt) => (
                    <button
                      key={opt.id}
                      type="button"
                      className={styleMode === opt.id ? "is-active" : ""}
                      onClick={() => setStyleMode(opt.id)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
                <span className="sn-forge-field-hint">
                  {styleMode === "card"
                    ? "所有层级均以柔和彩色圆角卡片区块呈现，并带展开折叠徽章。"
                    : "经典线式彩色分支，节点紧凑轻盈，适合高密度大纲。"}
                </span>
              </div>
            <label className="sn-forge-switch-row" data-testid="mindmap-free-gen-toggle">
              <span className="sn-forge-switch-copy">
                <strong>自由构建导图（不限课程资料）</strong>
                <small>无需导入资料，按主题与提示词直接构建</small>
              </span>
              <SettingSwitch
                checked={allowFreeGen}
                onChange={(e) => {
                  const next = e.target.checked
                  setAllowFreeGen(next)
                  if (next) setSelectedSourceIds([])
                }}
              />
            </label>

            <label className="sn-forge-field">
              <span>补充提示词（可选）</span>
              <textarea
                rows={2}
                className="sn-forge-textarea"
                placeholder="例如：按章节拆分，重点展开各定理的前提条件与推论…"
                value={extraPrompt}
                onChange={(e) => setExtraPrompt(e.target.value)}
              />
            </label>

            </CustomOptions>
            {selection.controls}
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelAvailable}>{MINDMAP_LAYOUT_OPTIONS.find(opt => opt.id === layout)?.label ?? "导图"}</PlanSummary>
              <Button
                type="button"
                variant="default"
                disabled={busy || !modelAvailable || !selection.canSubmit}
                onClick={() => void handleGenerate()}
                data-testid="mindmap-generate-btn"
              >
                <Sparkles size={14} />
                <span>{busy ? "正在提交任务…" : "生成交互思维导图"}</span>
              </Button>
            </div>
          </div>
        </div>
      ) : (
        <div className="sn-forge-body">
          <ReaderSlot group="read"><div className="sn-forge-paper-meta sn-mindmap-toolbar">
            <button className="sn-btn fusion-outline" onClick={()=>setOutlineOpen(true)}>大纲</button>
            {outlineOpen && <ChatSheet className="fusion-create" aria-label="导图大纲" dismiss={()=>setOutlineOpen(false)}>
              <button onClick={()=>setOutlineOpen(false)}>返回画布</button>
              <OutlineMarkdown content={active.content_markdown}/>
            </ChatSheet>}
            <div className="sn-mindmap-title-group">
              <Badge variant="accent" className="sn-mindmap-title-badge" title={active.title}>
                {active.title}
              </Badge>

              {/* Card vs Line visual style toggle */}
              <div
                className="sn-forge-seg sn-mindmap-seg"
                role="group"
                aria-label="导图样式偏好"
                data-testid="mindmap-style-toggle"
              >
                {MINDMAP_STYLE_OPTIONS.map((opt) => (
                  <button
                    key={opt.id}
                    type="button"
                    className={styleMode === opt.id ? "is-active" : ""}
                    data-testid={`mindmap-style-${opt.id}`}
                    onClick={() => setStyleMode(opt.id)}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="sn-forge-paper-ops sn-mindmap-ops">
              <HeaderFold surface="map" />
              {/* 6 XMind layouts selector */}
              <SelectDropdown<MindMapLayoutId>
                ariaLabel="导图结构布局"
                triggerTestId="mindmap-layout-select"
                size="compact"
                width="auto"
                className="sn-mindmap-layout-select"
                options={MINDMAP_LAYOUT_OPTIONS.map((opt) => ({
                  value: opt.id,
                  label: opt.label,
                }))}
                value={layout}
                onChange={(val) => setLayout(val)}
              />

              <div className="sn-mindmap-zoom-group" role="group" aria-label="画布缩放">
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => mmRef.current?.view.enlarge()}
                  title="放大"
                  aria-label="放大"
                >
                  <ZoomIn size={13} />
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => mmRef.current?.view.narrow()}
                  title="缩小"
                  aria-label="缩小"
                >
                  <ZoomOut size={13} />
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={handleExplicitFit}
                  title="自适应全图"
                  data-testid="mindmap-fit-btn"
                >
                  <Maximize2 size={13} />
                  <span>适配</span>
                </Button>
              </div>

              <ReaderSlot group="manage"><div className="sn-mindmap-menus-group">
                <div ref={exportMenuWrapRef} className="sn-mindmap-menu-wrap sn-mindmap-menu-wrap-export">
                  <Button
                    ref={exportTriggerRef}
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-haspopup="menu"
                    aria-expanded={exportMenuOpen}
                    data-testid="mindmap-export-menu-btn"
                    onClick={() => {
                      setMoreMenuOpen(false)
                      setConfirmDeleteId(null)
                      setExportMenuOpen((open) => !open)
                    }}
                  >
                    <Download size={13} />
                    <span>{exportingKind ? "导出中…" : "导出"}</span>
                    <ChevronDown
                      size={12}
                      aria-hidden="true"
                      className="sn-chevron-rot"
                      data-open={exportMenuOpen ? "true" : "false"}
                    />
                  </Button>
                  {exportMenuOpen && (<ActionPanel label={"导出思维导图"} dismiss={()=>setExportMenuOpen(false)}>
                    <div
                      className="sn-mindmap-menu"
                      role="menu"
                      aria-label="导出思维导图"
                      onKeyDown={(event) =>
                        handleDropdownKeyDown(
                          event,
                          () => setExportMenuOpen(false),
                          exportTriggerRef,
                        )
                      }
                    >
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-mindmap-menu-item"
                        disabled={!canExport || exportingKind !== null}
                        data-exam-export="svg"
                        onClick={() => void handleExportSvg()}
                        data-testid="mindmap-export-svg-btn"
                      >
                        <Download size={13} />
                        <span>导出 SVG</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-mindmap-menu-item"
                        disabled={!canExport || exportingKind !== null}
                        data-exam-export="png"
                        onClick={() => void handleExportPng()}
                        data-testid="mindmap-export-png-btn"
                      >
                        <Download size={13} />
                        <span>导出 PNG</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-mindmap-menu-item"
                        disabled={!canExport || exportingKind !== null}
                        onClick={() => void handleExportXMind()}
                        data-testid="mindmap-export-xmind-btn"
                      >
                        <Download size={13} />
                        <span>导出 .xmind</span>
                      </button>
                    </div></ActionPanel>
                  )}
                </div>

                <div ref={moreMenuWrapRef} className="sn-mindmap-menu-wrap sn-mindmap-menu-wrap-more">
                  <Button
                    ref={moreTriggerRef}
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-haspopup="menu"
                    aria-expanded={moreMenuOpen}
                    data-testid="mindmap-more-menu-btn"
                    onClick={() => {
                      setExportMenuOpen(false)
                      setConfirmDeleteId(null)
                      setMoreMenuOpen((open) => !open)
                    }}
                  >
                    <Ellipsis size={14} />
                    <span>更多</span>
                  </Button>
                  {moreMenuOpen && (<ActionPanel label={"更多操作"} dismiss={()=>setMoreMenuOpen(false)}>
                    <div
                      className="sn-mindmap-menu"
                      role="menu"
                      aria-label="更多导图操作"
                      onKeyDown={(event) =>
                        handleDropdownKeyDown(
                          event,
                          () => {
                            setMoreMenuOpen(false)
                            setConfirmDeleteId(null)
                          },
                          moreTriggerRef,
                        )
                      }
                    >
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-mindmap-menu-item"
                        data-testid="mindmap-publish-source-btn"
                        onClick={() => {
                          setMoreMenuOpen(false)
                          setConfirmDeleteId(null)
                          setPublishOpen(true)
                        }}
                      >
                        <BookPlus size={13} />
                        <span>加入来源</span>
                      </button>
                      {onAskTutor && (
                        <button
                          type="button"
                          role="menuitem"
                          className="sn-mindmap-menu-item"
                          data-testid="mindmap-ask-ai-btn"
                          onClick={() => {
                            setMoreMenuOpen(false)
                            setConfirmDeleteId(null)
                            onAskTutor(
                              selectedNodeText
                                ? `请结合本课资料，深入讲解思维导图节点「${selectedNodeText}」的核心原理与考法。`
                                : `请结合思维导图「${active.title}」，帮我梳理最核心的知识主线与高频考点，并指出易错处。`,
                            )
                          }}
                        >
                          <MessageSquare size={13} />
                          <span>问 AI</span>
                        </button>
                      )}
                      <div className="sn-mindmap-menu-sep" role="separator" />
                      {confirmDeleteId === active.id ? (
                        <div className="sn-mindmap-delete-confirm" role="group" aria-label="确认删除导图">
                          <span className="sn-mindmap-delete-confirm-msg">确定删除此导图？</span>
                          <div className="sn-mindmap-delete-confirm-actions">
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              data-testid="mindmap-delete-cancel-btn"
                              onClick={() => setConfirmDeleteId(null)}
                            >
                              取消
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              variant="destructive"
                              data-testid="mindmap-delete-confirm-btn"
                              onClick={() => void handleDelete(active.id)}
                            >
                              确认删除
                            </Button>
                          </div>
                        </div>
                      ) : (
                        <button
                          type="button"
                          role="menuitem"
                          className="sn-mindmap-menu-item is-danger"
                          data-testid="mindmap-delete-btn"
                          onClick={() => setConfirmDeleteId(active.id)}
                        >
                          <Trash2 size={13} />
                          <span>删除导图</span>
                        </button>
                      )}
                    </div></ActionPanel>
                  )}
                </div>
              </div></ReaderSlot>
            </div>
          </div></ReaderSlot>

          {publishOpen && (
            <PublishForgeSourceDialog
              key={`${active.id}:${active.revision}`}
              notebookId={notebookId}
              initialSelection={{ kind: "mindmap", asset_id: active.id, revision: active.revision }}
              title={active.title}
              onPublished={setNotice}
              onOpenSource={onOpenSource}
              onClose={() => setPublishOpen(false)}
            />
          )}

          {selectedNodeText && (
            <div
              className="sn-forge-alert"
              style={{
                margin: 0,
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 8,
              }}
            >
              <span
                style={{ display: "inline-flex", alignItems: "center", flexWrap: "wrap", gap: 4 }}
                data-testid="mindmap-selected-node-banner"
              >
                <span>已选中节点：「</span>
                <SafePlainMathContent content={selectedNodeText} className="sn-inline-plain-math" />
                <span>」</span>
              </span>
              <div style={{ display: "flex", gap: 6 }}>
                {onAskTutor && (
                  <Button
                    type="button"
                    size="sm"
                    variant="default"
                    data-testid="mindmap-node-ask-ai-btn"
                    onClick={() =>
                      onAskTutor(
                        `请结合本课资料，深入讲解思维导图节点「${selectedNodeText}」的核心原理与考法。`,
                      )
                    }
                  >
                    <MessageSquare size={12} />
                    <span>问 AI</span>
                  </Button>
                )}
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={savingCard}
                  onClick={() => void handleCreateCard()}
                >
                  <span>{savingCard ? "制卡中…" : "制闪卡"}</span>
                </Button>
              </div>
            </div>
          )}

          <div className="sn-forge-mindmap-canvas" data-interact={interact||undefined} data-testid="mindmap-canvas">
            {touchWorkspace && <div className="map-controls">
              <button type="button" onClick={handleExplicitFit}>适配</button>
              <button type="button" onClick={()=>{
                const mm=mmRef.current
                if (!mm) return
                // Leave room for the adjacent branches at reading size.
                // This is independent of fitting the entire tree.
                const width=containerRef.current?.clientWidth??0
                mm.view.setScale?.(width?Math.max(.8,Math.min(1,width/430)):1)
                if(mm.renderer?.root) mm.renderer.moveNodeToCenter?.(mm.renderer.root,false)
                const root=containerRef.current?.querySelector(".smm-node")?.getBoundingClientRect()
                const bounds=containerRef.current?.getBoundingClientRect()
                if(root?.width && bounds){
                  mm.view.x+=bounds.left+bounds.width/2-root.left-root.width/2
                  mm.view.y+=bounds.top+bounds.height/2-root.top-root.height/2
                  mm.view.transform()
                }
              }}>复位</button>
              <button type="button" className="map-interact" onClick={()=>setInteract(!interact)}>{interact?"退出全屏":"全屏交互"}</button>
            </div>}
            <div ref={containerRef} className="sn-forge-mindmap-host" />
            {!canExport && paneActive && <div className="map-loading">
              <div role="status" aria-busy={!cancelled && !error}>
                {cancelled ? "已取消绘制" : error ? "画布加载失败" : slow ? "导图较大，仍在绘制…" : "正在绘制导图…"}
              </div>
              {touchWorkspace && !cancelled && !error && <button className="sn-btn" onClick={()=>setCancelled(true)}>取消绘制</button>}
              {(cancelled || slow || error) && <button className="sn-btn" onClick={()=>{
                prefetch.current=null;setCancelled(false);setError(null);retry(n=>n+1)
              }}>重新绘制</button>}

            </div>}
            {narrowZoomHint && (
              <div className="sn-mindmap-canvas-hint" data-testid="mindmap-narrow-hint" role="status">
                {touchWorkspace ? "单指平移 · 双指缩放 · 适配看全图" : "可拖动查看 · 按钮缩放 · 点「适配」看全图"}
              </div>
            )}
          </div>

          <ReaderSlot group="edit"><div className="sn-forge-refine-bar">
            {refineJob && <div role="status" className="sn-forge-form-caption">
              {refineJob.stage_label} 可在工作台的制作进度中查看。
            </div>}
            <ForgeModelPicker preferFastEffort compact disabled={refining} onChange={handleModelChange} />
            <div className="sn-forge-refine-input-row">
              <AutoGrowTextarea
                className="sn-forge-input"
                minRows={1}
                maxRows={4}
                submitOnEnter
                onSubmit={() => {
                  if (!refining && modelAvailable && refineText.trim()) {
                    void handleRefine()
                  }
                }}
                placeholder="微调导图结构（例如：把第三章拆细一层，补充典型公式）…"
                value={refineText}
                onChange={(e) => setRefineText(e.target.value)}
              />
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={refining || !modelAvailable || !refineText.trim()}
                onClick={() => void handleRefine()}
              >
                {refining ? <RefreshCw size={13} /> : <Send size={13} />}
                <span>{refining ? "调整中…" : "调整导图"}</span>
              </Button>
            </div>
          </div></ReaderSlot>
        </div>
      )}
    </div>
  )
}
