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
import { ForgeModelPicker } from "./ForgeModelPicker"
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
import "./forge.css"

let mindMapLoaderPromise: Promise<typeof import("simple-mind-map").default> | null = null

async function loadSimpleMindMapEngine() {
  if (!mindMapLoaderPromise) {
    mindMapLoaderPromise = Promise.all([
      import("simple-mind-map"),
      import("simple-mind-map/src/plugins/Export.js"),
      import("simple-mind-map/src/plugins/ExportXMind.js"),
      import("simple-mind-map/src/plugins/RainbowLines.js"),
    ]).then(([mmMod, exportMod, xmindMod, rainbowMod]) => {
      const MindMap = mmMod.default
      MindMap.usePlugin(exportMod.default)
        .usePlugin(xmindMod.default)
        .usePlugin(rainbowMod.default)
      return MindMap
    })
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

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement("a")
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function downloadDataUrl(dataUrl: string, filename: string) {
  const a = document.createElement("a")
  a.href = dataUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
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
  const cachedInit = mindMapsMemoryCache.get(notebookId)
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
  const [selectedNodeText, setSelectedNodeText] = useState<string | null>(null)
  const [modelSelection, setModelSelection] = useState<ForgeModelSelection>({})
  const [modelAvailable, setModelAvailable] = useState(false)

  // XMind-style layout & visual style preferences (persisted locally)
  const initialPrefs = useMemo(() => loadMindMapPrefs(), [])
  const [layout, setLayout] = useState<MindMapLayoutId>(initialPrefs.layout)
  const [styleMode, setStyleMode] = useState<MindMapStyleMode>(initialPrefs.styleMode)

  const handleModelChange = useCallback(
    (sel: ForgeModelSelection, meta: { available: boolean; label: string }) => {
      setModelSelection(sel)
      setModelAvailable(meta.available)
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

  const containerRef = useRef<HTMLDivElement | null>(null)
  const mmRef = useRef<SimpleMindMapInstance | null>(null)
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
  const [extraPrompt, setExtraPrompt] = useState("")
  const [allowFreeGen, setAllowFreeGen] = useState(false)
  const [refineText, setRefineText] = useState("")

  useEffect(() => {
    saveMindMapPrefs({ layout, styleMode })
  }, [layout, styleMode])

  useEffect(() => {
    setDifficulty(defaultDifficulty)
  }, [defaultDifficulty, notebookId])

  const load = useCallback(
    async (opts?: { silent?: boolean; preferId?: string | null; forceCreate?: boolean }) => {
      if (!opts?.silent && !mindMapsMemoryCache.has(notebookId)) setLoading(true)
      setError(null)
      try {
        const list = await listMindMaps(notebookId)
        mindMapsMemoryCache.set(notebookId, list)
        setMaps(list)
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
        setError(err instanceof Error ? err.message : "加载思维导图失败")
      } finally {
        setLoading(false)
      }
    },
    [notebookId],
  )

  useEffect(() => {
    void load({
      silent: mindMapsMemoryCache.has(notebookId),
      preferId: focusMode === "view" ? focusAssetId : null,
      forceCreate: focusMode === "create",
    })
  }, [load, notebookId])

  useEffect(() => {
    if (refreshNonce > 0) {
      void load({ silent: true, preferId: focusMode === "view" ? focusAssetId : null })
    }
  }, [refreshNonce, focusMode, focusAssetId, load])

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

  const currentTree = useMemo(() => {
    if (!active) return null
    return markdownToSimpleMindMapTree(
      active.content_markdown,
      active.title,
      styleMode,
      isDarkTheme,
      palette,
    )
  }, [active, styleMode, isDarkTheme, palette])

  const [renderedMap, setRenderedMap] = useState<{
    tree: typeof currentTree
    layout: MindMapLayoutId
  } | null>(null)
  const canExport = renderedMap?.tree === currentTree && renderedMap.layout === layout

  useEffect(() => {
    if (!active || creatingMode || !containerRef.current || !currentTree) return
    const container = containerRef.current
    let disposed = false
    let resizeObserver: ResizeObserver | null = null
    let waitSizeObserver: ResizeObserver | null = null
    let stopWaitVisibility: (() => void) | null = null
    let stopActiveVisibility: (() => void) | null = null
    let cancelWaitPromise: (() => void) | null = null
    let clearRevealRenderedListener: (() => void) | null = null
    let fitTimer: number | null = null
    let refitTimer: number | null = null
    let revealRaf: number | null = null

    const themeConfig = { ...buildSimpleMindMapThemeConfig(styleMode, layout, isDarkTheme), backgroundColor: palette.paper }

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

    void Promise.all([loadSimpleMindMapEngine(), waitForMeasurableBox()])
      .then(([MindMap, ready]) => {
        if (disposed || !ready || !container) return
        if (!isMindMapContainerMeasurable(container)) return
        container.innerHTML = ""
        const mm = new MindMap({
          el: container,
          data: currentTree,
          layout,
          themeConfig,
          readonly: true,
          fit: false,
          alwaysShowExpandBtn: true,
          mousewheelAction: "zoom",
          enableFreeDrag: false,
          textAutoWrapWidth: 360,
          rainbowLinesConfig: {
            open: true,
            colorsList: [palette.accent, ...XMIND_RAINBOW_COLORS],
          },
          exportPaddingX: 32,
          exportPaddingY: 32,
        }) as SimpleMindMapInternals
        mmRef.current = mm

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
          if (isNarrow) {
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
          setRenderedMap({ tree: currentTree, layout })
          if (!isMindMapContainerMeasurable(container)) {
            needsRevealRefit = true
            return
          }
          safeAutoFitNow()
        }
        mm.on("node_tree_render_end", onRendered)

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

        fitTimer = window.setTimeout(() => {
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
          if (significantResize) {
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
  }, [active, creatingMode, currentTree, layout, styleMode, isDarkTheme, palette])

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

  const handleGenerate = async () => {
    setBusy(true)
    setError(null)
    setNotice(null)
    const payload = {
      title: title.trim() || undefined,
      difficulty,
      layout,
      style_mode: styleMode,
      source_ids: selectedSourceIds,
      extra_prompt: extraPrompt.trim(),
      allow_free_generation: allowFreeGen,
      ...modelSelection,
    }
    try {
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
    if (!canExport || !mmRef.current?.doExport || !active) return
    setExportMenuOpen(false)
    setExportingKind("svg")
    setError(null)
    try {
      // The selection/notice bars can move the canvas without triggering ResizeObserver.
      mmRef.current.resize()
      const dataUrl = await mmRef.current.doExport.svg(safeFilename(active.title))
      downloadDataUrl(dataUrl, `${safeFilename(active.title)}.svg`)
      setNotice("已导出高清 SVG 矢量思维导图。")
    } catch (err) {
      setError(err instanceof Error ? `导出 SVG 失败：${err.message}` : "导出 SVG 失败")
    } finally {
      setExportingKind(null)
    }
  }

  const handleExportPng = async () => {
    if (!canExport || !mmRef.current?.doExport || !active) return
    setExportMenuOpen(false)
    setExportingKind("png")
    setError(null)
    try {
      // The selection/notice bars can move the canvas without triggering ResizeObserver.
      mmRef.current.resize()
      const dataUrl = await mmRef.current.doExport.png(safeFilename(active.title), false)
      downloadDataUrl(dataUrl, `${safeFilename(active.title)}.png`)
      setNotice("已导出高清 PNG 思维导图。")
    } catch (err) {
      setError(err instanceof Error ? `导出 PNG 失败：${err.message}` : "导出 PNG 失败，可改用「导出 SVG」。")
    } finally {
      setExportingKind(null)
    }
  }

  const handleExportXMind = async () => {
    if (!canExport || !mmRef.current?.doExportXMind || !active || !currentTree) return
    setExportMenuOpen(false)
    setExportingKind("xmind")
    setError(null)
    try {
      const cleanTree = stripRichTextForXMind(currentTree)
      const blob = await mmRef.current.doExportXMind.xmind(cleanTree, safeFilename(active.title))
      downloadBlob(blob, `${safeFilename(active.title)}.xmind`)
      setNotice("已导出原生 .xmind 文件，可直接在 XMind 中打开继续编辑。")
    } catch (err) {
      setError(err instanceof Error ? `导出 XMind 失败：${err.message}` : "导出 XMind 失败")
    } finally {
      setExportingKind(null)
    }
  }

  return (
    <div className="sn-forge-view" data-testid="forge-mindmap-view">
      <header className="sn-forge-header">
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
          <Button data-new-only={!active || undefined}
            type="button"
            size="sm"
            variant={creatingMode ? "secondary" : "default"}
            onClick={() => focusAssetId && onOpenCreate ? onOpenCreate() : setCreatingMode((v) => !v)}
          >
            <Plus size={13} />
            <span>{creatingMode && active ? "返回导图" : "新建导图"}</span>
          </Button>
        </div>
      </header>

      {error && (
        <div className="sn-forge-alert is-error" role="alert">
          {error}
        </div>
      )}
      {notice && <div className="sn-forge-alert">{notice}</div>}

      {loading ? (
        <div className="sn-forge-empty">正在加载思维导图…</div>
      ) : focusAssetId && !active ? (
        <div className="sn-forge-empty" role="status">此成果已移除或暂不可用。</div>
      ) : creatingMode || !active ? (
        <div className="sn-forge-body">
          <div className="sn-plan-form sn-forge-form-card" style={contentZoomStyle}>
            <CreationPlan kind="map" title={title || notebookTitle} summary={MINDMAP_LAYOUT_OPTIONS.find(opt => opt.id === layout)?.label ?? "导图"}>
              <div className="sn-plan-branches">
                {sources.filter(s => selectedSourceIds.includes(s.id)).slice(0,4).map(s => <p key={s.id}>{s.filename}<small>└ 概念与分支</small></p>)}
                {!selectedSourceIds.length && <p>一级主题 → 二级概念 → 示例</p>}
              </div><small>{MINDMAP_LAYOUT_OPTIONS.find(o => o.id === layout)?.hint}</small>
            </CreationPlan>
            <ForgeSourcePicker compact
              notebookId={notebookId}
                label="导图依据来源"
              sources={sources}
              selectedSourceIds={selectedSourceIds}
              onChange={setSelectedSourceIds}
            />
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
            <div className="sn-forge-form-grid">
              <label className="sn-forge-field">
                <span>导图中心主题（可选）</span>
                <input
                  type="text"
                  className="sn-forge-input"
                  placeholder={`${notebookTitle} · 知识体系全景图`}
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                />
              </label>
              <label className="sn-forge-field">
                <span>细化深度档位</span>
                <select
                  className="sn-forge-select"
                  value={difficulty}
                  onChange={(e) => setDifficulty(e.target.value as ForgeDifficulty)}
                >
                  {FORGE_DIFFICULTY_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="sn-forge-field">
                <span>导图结构类型（生成前选定，AI 按该逻辑组织）</span>
                <select
                  className="sn-forge-select"
                  value={layout}
                  onChange={(e) => setLayout(e.target.value as MindMapLayoutId)}
                  data-testid="mindmap-create-layout-select"
                >
                  {MINDMAP_LAYOUT_OPTIONS.map((opt) => (
                    <option key={opt.id} value={opt.id}>
                      {opt.label}
                    </option>
                  ))}
                </select>
                <span className="sn-forge-field-hint">
                  {MINDMAP_LAYOUT_OPTIONS.find((o) => o.id === layout)?.hint}
                </span>
              </label>

              <div className="sn-forge-field">
                <span>视觉呈现样式</span>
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
            </div>


            <label className="sn-forge-free-toggle" data-testid="mindmap-free-gen-toggle">
              <input
                type="checkbox"
                checked={allowFreeGen}
                onChange={(e) => {
                  const next = e.target.checked
                  setAllowFreeGen(next)
                  if (next) setSelectedSourceIds([])
                }}
              />
              <span>
                <strong>自由构建导图（不限课程资料）</strong>
                <small>无需导入资料即可按主题与提示词直接构建知识导图</small>
              </span>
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

            <details className="sn-plan-model">
              <summary>高级设置与模型 <small>{modelAvailable ? "已选择模型" : "检查可用模型"}</small></summary>
              <ForgeModelPicker preferFastEffort disabled={busy} onChange={handleModelChange} />
            </details>
            <div className="sn-plan-submit sn-forge-form-footer">
              <PlanSummary count={selectedSourceIds.length} free={allowFreeGen} available={modelAvailable}>{MINDMAP_LAYOUT_OPTIONS.find(opt => opt.id === layout)?.label ?? "导图"}</PlanSummary>
              <Button
                type="button"
                variant="default"
                disabled={busy || !modelAvailable}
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
          <div className="sn-forge-paper-meta sn-mindmap-toolbar">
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
              {/* 6 XMind layouts selector */}
              <select
                className="sn-forge-select sn-forge-select-sm sn-mindmap-layout-select"
                aria-label="导图结构布局"
                data-testid="mindmap-layout-select"
                value={layout}
                onChange={(e) => setLayout(e.target.value as MindMapLayoutId)}
              >
                {MINDMAP_LAYOUT_OPTIONS.map((opt) => (
                  <option key={opt.id} value={opt.id}>
                    {opt.label}
                  </option>
                ))}
              </select>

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

              <div className="sn-mindmap-menus-group">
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
                  {exportMenuOpen && (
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
                    </div>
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
                  {moreMenuOpen && (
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
                    </div>
                  )}
                </div>
              </div>
            </div>
          </div>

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

          <div className="sn-forge-mindmap-canvas" data-testid="mindmap-canvas">
            <div ref={containerRef} className="sn-forge-mindmap-host" />
            {narrowZoomHint && (
              <div className="sn-mindmap-canvas-hint" data-testid="mindmap-narrow-hint" role="status">
                可拖动查看 · 按钮缩放 · 点「适配」看全图
              </div>
            )}
          </div>

          <div className="sn-forge-refine-bar">
            {refineJob && <div role="status" className="sn-forge-form-caption">
              {refineJob.stage_label} 可在工作台的制作进度中查看。
            </div>}
            <ForgeModelPicker preferFastEffort compact disabled={refining} onChange={handleModelChange} />
            <div className="sn-forge-refine-input-row">
              <input
                type="text"
                className="sn-forge-input"
                placeholder="微调导图结构（例如：把第三章拆细一层，补充典型公式）…"
                value={refineText}
                onChange={(e) => setRefineText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault()
                    void handleRefine()
                  }
                }}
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
          </div>
        </div>
      )}
    </div>
  )
}
