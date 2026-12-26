import { attachDocumentPinch, documentPinch } from "../documentPinch"
import { useSwipePager } from "../useSwipePager"
import { flushSync } from "react-dom"
import { HotPreview } from "../HotPreview"
import { HeaderFold } from "../HeaderFold"
import { Choice } from "./../Choice"
import { clampPdfFlowSize, DEFAULT_PDF_FLOW_SIZE, MAX_READING_SIZE, MIN_READING_SIZE } from "../preferences"
import { PdfFlowPrefContext } from "../useWorkspacePreferences"
import { TypographyRangeControl } from "../TypographyRangeControl"
import { WorkspaceLink } from "../../cloud/Media"
import {
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react"
import { ChevronLeft, ChevronRight, Minus, Plus } from "lucide-react"
import * as pdfjsLib from "pdfjs-dist"
import type {
  PDFDocumentLoadingTask,
  PDFDocumentProxy,
  PDFPageProxy,
  RenderTask,
} from "pdfjs-dist"
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url"
import { IconDownload, IconMore, SourceKindIcon } from "../icons"
import { SafePlainMathContent } from "../markdown/SafeMarkdownContent"
import {
  type TabNativeZoomStatus,
  type ZoomPoint,
  useRegisterTabNativeZoom,
} from "../tabs/tabZoomContext"
import { useWorkspaceScale } from "../workspaceScaleContext"
import { wheelZoomFactor } from "../tabs/tabZoomModel"
import {
  formatFileSize,
  formatLocatorLabel,
  validateDocxCitationTarget,
  validatePdfCitationTarget,
  ZOOM_LEVELS,
} from "./formatters"
import {
  buildContinuousPageLayouts,
  computeFitWidthScale,
  computeRenderWindow,
  computeVisiblePage,
  computeZoomAnchoredScrollTop,
  DEFAULT_PDF_PAGE_SIZE,
  getPageTargetScrollTop,
  PDF_PAGE_GAP_PX,
  PDF_STAGE_PADDING_PX,
  type PdfPageDimension,
  type PdfPageLayout,
} from "./pdfContinuousLayout"
import {
  DEFAULT_NATIVE_PDF_TIMEOUT_MS,
  DEFAULT_OFFICE_PREVIEW_TIMEOUT_MS,
  FAST_PDF_RANGE_CHUNK_SIZE,
  formatPdfPreviewError,
  openPdfPreviewSource,
  PdfPreviewTransportError,
  type PdfLoadProgress,
  type ExamNotebookPdfRangeTransport,
} from "./pdfTransport"
import {
  clampReadingPage,
  loadReadingPosition,
  resolveInitialReadingPage,
  saveReadingPosition,
} from "./readingPosition"
import type {
  CitationNavigationTarget,
  CitationUnavailableDetail,
  SourceIndexDisplayStatus,
  SourceKind,
} from "./types"

let workerConfigured = false
const MAX_RASTER_PIXELS = 8_000_000
const ZOOM_RENDER_DELAY_MS = 120
function ensureWorkerConfigured(): void {
  if (!workerConfigured) {
    pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl
    workerConfigured = true
  }
}

const useIsomorphicLayoutEffect =
  typeof window !== "undefined" ? useLayoutEffect : useEffect

export interface PdfCanvasViewerProps {
  url: string
  previewBlob?: Blob
  filename: string
  downloadUrl: string
  kind?: SourceKind
  indexStatus?: SourceIndexDisplayStatus
  isOfficePreview?: boolean
  notebookId?: string
  sourceId?: string
  sourceVersion?: number
  citationNavigation?: CitationNavigationTarget | null
  onCitationUnavailable?: (detail: CitationUnavailableDetail) => void
  extraToolbarControls?: ReactNode | ((doc:PDFDocumentProxy|null)=>ReactNode)
  renderPageOverlay?: (pageNumber: number) => ReactNode
  initiallyFitWidth?: boolean
}

interface PdfCitationNotice {
  reason: string
  filename: string
  locatorLabel: string
  excerpt: string
}

interface PdfCitationContext {
  title: string
  subtitle: string | null
  note: string | null
  excerpt: string
}

type PdfZoomMode = "manual" | "fit-width"

function getPreviewIndexNote(
  indexStatus: SourceIndexDisplayStatus | undefined,
): string | null {
  switch (indexStatus) {
    case "ready":
      return "该资料的检索索引仍可用（左侧「可检索」仅表示文本索引完成，与页面内预览相互独立）。"
    case "indexing":
      return "该资料正在后台建立索引，页面内预览与索引状态相互独立。"
    case "no_text":
      return "该资料未提取到可检索文本，页面内预览与索引状态相互独立。"
    case "failed":
      return "该资料的检索索引状态独立显示于左侧来源栏。"
    default:
      return null
  }
}

function clearCanvasElement(canvas: HTMLCanvasElement): void {
  const ctx = canvas.getContext("2d")
  if (ctx) {
    ctx.clearRect(0, 0, canvas.width, canvas.height)
  }
  canvas.width = 0
  canvas.height = 0
  delete canvas.dataset.rasterScale
}

// Only mount text for pages inside the existing raster window.
function SelectablePage({doc,page,scale}:{doc:PDFDocumentProxy,page:number,scale:number}){
  const ref=useRef<HTMLDivElement>(null)
  useEffect(()=>{
    const host=ref.current
    if(!host?.closest(".sn-workspace:not([data-fusion=desktop])"))return
    let stopped=false
    let layer:pdfjsLib.TextLayer|undefined
    void doc.getPage(page).then(async pdf=>{
      if(stopped)return
      const viewport=pdf.getViewport({scale})
      host.style.setProperty("--total-scale-factor",String(scale*pdf.userUnit))
      layer=new pdfjsLib.TextLayer({container:host,viewport,textContentSource:pdf.streamTextContent()})
      await layer.render()
    }).catch(()=>{if(!stopped)host.replaceChildren()})
    return ()=>{stopped=true;layer?.cancel();host.replaceChildren()}
  },[doc,page,scale])
  return <div ref={ref} className="pdf-selectable"/>
}

export default function PdfCanvasViewer({
  url,
  previewBlob,
  renderPageOverlay,
  filename,
  downloadUrl,
  kind = "pdf",
  indexStatus,
  isOfficePreview = false,
  notebookId,
  sourceId,
  sourceVersion,
  citationNavigation,
  onCitationUnavailable,
  extraToolbarControls,
  initiallyFitWidth = false,
}: PdfCanvasViewerProps) {
  const stageRef = useRef<HTMLDivElement | null>(null)
  const stackRef = useRef<HTMLDivElement | null>(null)
  const pageInputRef = useRef<HTMLInputElement | null>(null)
  const canvasMapRef = useRef<Map<number, HTMLCanvasElement>>(new Map())
  const canvasRefCallbacksRef = useRef<Map<number, (node: HTMLCanvasElement | null) => void>>(new Map())
  const getCanvasRefCallback = useCallback((pageNumber: number) => {
    let cb = canvasRefCallbacksRef.current.get(pageNumber)
    if (!cb) {
      cb = (node: HTMLCanvasElement | null) => {
        if (node) {
          canvasMapRef.current.set(pageNumber, node)
        } else {
          canvasMapRef.current.delete(pageNumber)
        }
      }
      canvasRefCallbacksRef.current.set(pageNumber, cb)
    }
    return cb
  }, [])
  const renderTasksRef = useRef<Map<number, RenderTask>>(new Map())
  const loadedPagesRef = useRef<Map<number, PDFPageProxy>>(new Map())
  const renderedKeyMapRef = useRef<Map<number, string>>(new Map())
  const docRef = useRef<PDFDocumentProxy | null>(null)
  const loadingTaskRef = useRef<PDFDocumentLoadingTask | null>(null)
  const rangeTransportRef = useRef<ExamNotebookPdfRangeTransport | null>(null)
  const fetchAbortRef = useRef<AbortController | null>(null)
  const docTokenRef = useRef(0)
  const renderEpochRef = useRef(0)
  const pageRef = useRef(1)
  const scrollTopRef = useRef(0)
  const scrollRafRef = useRef<number | null>(null)
  const pendingJumpPageRef = useRef<number | null>(null)
  const programmaticScrollRef = useRef<{
    page: number
    targetScrollTop: number
    expiresAt: number
  } | null>(null)
  const prevLayoutsRef = useRef<readonly PdfPageLayout[]>([])
  const zoomAnchorRef = useRef<{ page: number; point: ZoomPoint; x: number; y: number } | null>(null)
  const pageLayoutsRef = useRef<readonly PdfPageLayout[]>([])
  const renderWindowSetRef = useRef<ReadonlySet<number>>(new Set())
  const toolbarRef = useRef<HTMLDivElement | null>(null)
  const menuWrapRef = useRef<HTMLDivElement | null>(null)
  const lastHandledNavIdRef = useRef<number | null>(null)
  const citationNavRef = useRef(citationNavigation)
  citationNavRef.current = citationNavigation
  const onCitationUnavailableRef = useRef(onCitationUnavailable)
  onCitationUnavailableRef.current = onCitationUnavailable

  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null)
  const [numPages, setNumPages] = useState(0)
  const [page, setPage] = useState(1)
  const [pageInput, setPageInput] = useState("1")
  const [zoomMode, setZoomMode] = useState<PdfZoomMode>(initiallyFitWidth || window.innerWidth<1280 ? "fit-width" : "manual")
  const [scale, setScale] = useState<number>(1)
  const [viewportSize, setViewportSize] = useState<{
    width: number
    height: number
  }>({ width: 760, height: 680 })
  const [scrollTop, setScrollTop] = useState(0)
  const [defaultPageSize, setDefaultPageSize] = useState<PdfPageDimension>(
    DEFAULT_PDF_PAGE_SIZE,
  )
  const [pageDimensions, setPageDimensions] = useState<
    ReadonlyMap<number, PdfPageDimension>
  >(() => new Map())
  const [renderedPages, setRenderedPages] = useState<ReadonlySet<number>>(
    () => new Set(),
  )
  const [loadingDoc, setLoadingDoc] = useState(true)
  const [loadProgress, setLoadProgress] = useState<PdfLoadProgress | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [toolbarWidth, setToolbarWidth] = useState(760)
  const [moreOpen, setMoreOpen] = useState(false)
  const [citationNotice, setCitationNotice] = useState<PdfCitationNotice | null>(
    null,
  )
  const [activeCitationPage, setActiveCitationPage] = useState<number | null>(
    null,
  )
  const [activeCitationLabel, setActiveCitationLabel] = useState<string | null>(
    null,
  )
  const [citationContext, setCitationContext] =
    useState<PdfCitationContext | null>(null)
  const uiScale = useWorkspaceScale()

  const defaultPageSizeRef = useRef<PdfPageDimension>(DEFAULT_PDF_PAGE_SIZE)
  defaultPageSizeRef.current = defaultPageSize

  const activeCitationPageRef = useRef(activeCitationPage)
  activeCitationPageRef.current = activeCitationPage

  const effectiveScale = useMemo(() => {
    if (zoomMode === "fit-width") {
      return computeFitWidthScale(
        viewportSize.width,
        defaultPageSize.width,
        PDF_STAGE_PADDING_PX * 2,
      )
    }
    return scale
  }, [zoomMode, viewportSize.width, defaultPageSize.width, scale])

  const effectiveScaleRef = useRef(effectiveScale)
  effectiveScaleRef.current = effectiveScale
  const [rasterScale, setRasterScale] = useState(effectiveScale)
  useEffect(() => {
    if (!pdfDoc) {
      setRasterScale(effectiveScale)
      return
    }
    const timer = window.setTimeout(() => setRasterScale(effectiveScale), ZOOM_RENDER_DELAY_MS)
    return () => window.clearTimeout(timer)
  }, [effectiveScale, pdfDoc])
  const zoomModeRef = useRef(zoomMode)
  zoomModeRef.current = zoomMode

  const zoomStatus: TabNativeZoomStatus = error
    ? "unavailable"
    : loadingDoc
      ? "loading"
      : "ready"
  const zoomStatusRef = useRef<TabNativeZoomStatus>(zoomStatus)
  zoomStatusRef.current = zoomStatus

  const pageLayouts = useMemo(
    () =>
      buildContinuousPageLayouts(
        numPages,
        pageDimensions,
        defaultPageSize,
        effectiveScale,
        PDF_PAGE_GAP_PX,
      ),
    [numPages, pageDimensions, defaultPageSize, effectiveScale],
  )
  pageLayoutsRef.current = pageLayouts

  const android = /Android/i.test(navigator.userAgent)
  const renderWindowKey = android
    ? pageLayouts.slice(Math.max(0,page-3),page+2).map(layout=>layout.page).join(",")
    : computeRenderWindow(
    pageLayouts,
    scrollTop,
    viewportSize.height,
    page,
    PDF_STAGE_PADDING_PX,
  ).join(",")
  const renderWindow = useMemo(
    () => (renderWindowKey ? renderWindowKey.split(",").map(Number) : []),
    [renderWindowKey],
  )
  const renderWindowSet = useMemo(
    () => new Set(renderWindow),
    [renderWindow],
  )
  renderWindowSetRef.current = renderWindowSet

  useEffect(() => {
    const el = toolbarRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const updateWidth = () => {
      const next = el.clientWidth
      if (next > 0) setToolbarWidth(next)
    }
    updateWidth()
    const observer = new ResizeObserver(updateWidth)
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const el = stageRef.current
    if (!el || typeof ResizeObserver === "undefined") return
    const updateStageSize = () => {
      const nextWidth = el.clientWidth
      const nextHeight = el.clientHeight
      if (nextWidth > 0 && nextHeight > 0) {
        setViewportSize((prev) =>
          Math.abs(prev.width - nextWidth) <= 1 &&
          Math.abs(prev.height - nextHeight) <= 1
            ? prev
            : { width: nextWidth, height: nextHeight },
        )
      }
    }
    updateStageSize()
    const observer = new ResizeObserver(updateStageSize)
    observer.observe(el)
    return () => observer.disconnect()
  }, [error])

  useEffect(() => {
    if (!moreOpen) return
    const handleOutside = (event: MouseEvent) => {
      if (
        menuWrapRef.current &&
        !menuWrapRef.current.contains(event.target as Node)
      ) {
        setMoreOpen(false)
      }
    }
    const handleEsc = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setMoreOpen(false)
    }
    document.addEventListener("mousedown", handleOutside)
    document.addEventListener("keydown", handleEsc)
    return () => {
      document.removeEventListener("mousedown", handleOutside)
      document.removeEventListener("keydown", handleEsc)
    }
  }, [moreOpen])

  const cancelAllPageRenders = useCallback(() => {
    renderEpochRef.current += 1
    for (const task of renderTasksRef.current.values()) {
      try {
        task.cancel()
      } catch {
        // Ignore cancellation errors on disposed render tasks.
      }
    }
    renderTasksRef.current.clear()
  }, [])

  const clearAllCanvasesAndPages = useCallback(() => {
    for (const canvas of canvasMapRef.current.values()) {
      clearCanvasElement(canvas)
    }
    renderedKeyMapRef.current.clear()
    for (const pdfPage of loadedPagesRef.current.values()) {
      try {
        pdfPage.cleanup()
      } catch {
        // Ignore cleanup errors on already-destroyed pages.
      }
    }
    loadedPagesRef.current.clear()
  }, [])

  const stopActiveTasks = useCallback(() => {
    cancelAllPageRenders()
    if (scrollRafRef.current !== null && typeof window !== "undefined") {
      window.cancelAnimationFrame(scrollRafRef.current)
      scrollRafRef.current = null
    }
    if (fetchAbortRef.current) {
      fetchAbortRef.current.abort()
      fetchAbortRef.current = null
    }
    if (rangeTransportRef.current) {
      try {
        rangeTransportRef.current.abort()
      } catch {
        // Ignore abort errors on disposed range transport.
      }
      rangeTransportRef.current = null
    }
    clearAllCanvasesAndPages()
    if (loadingTaskRef.current) {
      void loadingTaskRef.current.destroy().catch(() => {})
      loadingTaskRef.current = null
    }
    if (docRef.current) {
      void docRef.current.loadingTask.destroy().catch(() => {})
      docRef.current = null
    }
  }, [cancelAllPageRenders, clearAllCanvasesAndPages])

  const getStagePaddingTop = useCallback((): number => {
    const stack = stackRef.current
    if (stack && stack.offsetTop > 0) {
      return stack.offsetTop
    }
    return PDF_STAGE_PADDING_PX
  }, [])

  const applyProgrammaticScroll = useCallback(
    (targetTop: number, targetPage: number) => {
      const stage = stageRef.current
      if (!stage) return
      stage.scrollTop = Math.max(0, targetTop)
      const actualTop = stage.scrollTop
      scrollTopRef.current = actualTop
      programmaticScrollRef.current = {
        page: targetPage,
        targetScrollTop: actualTop,
        expiresAt:
          (typeof performance !== "undefined" ? performance.now() : Date.now()) +
          350,
      }
      setScrollTop((prev) => (Math.abs(prev - actualTop) <= 1 ? prev : actualTop))
    },
    [],
  )

  const rememberZoomAnchor = useCallback((point?: ZoomPoint) => {
    const stage = stageRef.current
    if (!stage) return
    const frame = stage.getBoundingClientRect()
    const clientX = point && point.clientX >= frame.left && point.clientX <= frame.right
      ? point.clientX : frame.left + frame.width / 2
    const clientY = point && point.clientY >= frame.top && point.clientY <= frame.bottom
      ? point.clientY : frame.top + frame.height / 2
    const hit = document.elementFromPoint(clientX, clientY)?.closest<HTMLElement>("[data-pdf-page]")
    const slot = hit && stage.contains(hit) ? hit : stage.querySelector<HTMLElement>('[data-active-page="true"]')
    if (!slot) return
    const rect = slot.getBoundingClientRect()
    if (rect.width <= 0 || rect.height <= 0) return
    zoomAnchorRef.current = {
      page: Number(slot.dataset.pdfPage),
      point: { clientX, clientY },
      x: Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)),
      y: (clientY - rect.top) / rect.height,
    }
  }, [])

  const applyManualZoom = useCallback((target: number, point?: ZoomPoint) => {
    const next = Math.max(ZOOM_LEVELS[0], Math.min(ZOOM_LEVELS[ZOOM_LEVELS.length - 1], target))
    if (next === effectiveScaleRef.current && zoomModeRef.current === "manual") return
    rememberZoomAnchor(point)
    effectiveScaleRef.current = next
    setZoomMode("manual")
    setScale(next)
  }, [rememberZoomAnchor])

  // Load PDF document via existing canvas-negotiated range transport
  useEffect(() => {
    ensureWorkerConfigured()
    const token = ++docTokenRef.current
    stopActiveTasks()

    pageRef.current = 1
    scrollTopRef.current = 0
    pendingJumpPageRef.current = null
    programmaticScrollRef.current = null
    prevLayoutsRef.current = []
    if (stageRef.current) {
      stageRef.current.scrollTop = 0
    }

    setPdfDoc(null)
    setNumPages(0)
    setPage(1)
    setPageInput("1")
    setScrollTop(0)
    setDefaultPageSize(DEFAULT_PDF_PAGE_SIZE)
    setPageDimensions(new Map())
    setRenderedPages(new Set())
    setLoadingDoc(true)
    setLoadProgress(null)
    setError(null)
    setCitationNotice(null)
    setActiveCitationPage(null)
    setActiveCitationLabel(null)
    setCitationContext(null)

    const abortController = new AbortController()
    fetchAbortRef.current = abortController

    let cancelled = false

    const handleLoadFailure = (err: unknown) => {
      if (cancelled || docTokenRef.current !== token) {
        return
      }
      if (err instanceof PdfPreviewTransportError && err.kind === "aborted") {
        return
      }
      const name = (err as { name?: string } | null)?.name
      if (name === "AbortException" || name === "AbortError") {
        return
      }
      stopActiveTasks()
      setPdfDoc(null)
      setNumPages(0)
      setRenderedPages(new Set())
      setLoadingDoc(false)
      setLoadProgress(null)
      setError(formatPdfPreviewError(err, isOfficePreview))

      const pendingNav = citationNavRef.current
      if (
        pendingNav &&
        sourceId &&
        pendingNav.sourceId === sourceId &&
        pendingNav.navigationId !== lastHandledNavIdRef.current
      ) {
        lastHandledNavIdRef.current = pendingNav.navigationId
        const reason = isOfficePreview
          ? "无法加载文档分页预览，以下为保留的原文定位与摘录，仍可下载原件。"
          : "无法读取原件文档，以下为保留的历史摘录。"
        setCitationNotice({
          reason,
          filename: pendingNav.filename,
          locatorLabel: formatLocatorLabel(pendingNav.locator),
          excerpt: pendingNav.excerpt,
        })
        onCitationUnavailableRef.current?.({
          sourceId: pendingNav.sourceId,
          sourceVersion: pendingNav.sourceVersion,
          locator: pendingNav.locator,
          reason,
        })
      }
    }

    // A generated handout is already local. PDF.js owns its buffer, so read
    // a fresh copy for each attempt and leave the downloadable blob intact.
    const source = previewBlob
      ? previewBlob.arrayBuffer().then(data => ({
          mode: "inline" as const, data: new Uint8Array(data), totalBytes: data.byteLength,
        }))
      : openPdfPreviewSource({
          url,
          signal: abortController.signal,
          chunkSize: FAST_PDF_RANGE_CHUNK_SIZE,
          timeoutMs: isOfficePreview
            ? DEFAULT_OFFICE_PREVIEW_TIMEOUT_MS
            : DEFAULT_NATIVE_PDF_TIMEOUT_MS,
          rangeTimeoutMs: DEFAULT_NATIVE_PDF_TIMEOUT_MS,
          maxRetries: 2,
          rangeMaxRetries: 1,
          onProgress: (progress) => {
            if (!cancelled && docTokenRef.current === token) {
              setLoadProgress(progress)
            }
          },
          onFatalRangeError: (rangeErr) => {
            handleLoadFailure(rangeErr)
          },
        })
    void source.then((opened) => {
        if (cancelled || docTokenRef.current !== token) {
          if (opened.mode === "range") {
            opened.transport.abort()
          }
          return
        }

        const commonOptions = {
          cMapUrl: "/pdf-resources/cmaps/",
          standardFontDataUrl: "/pdf-resources/standard_fonts/",
          useWasm: false,
          useWorkerFetch: false,
          enableXfa: false,
        }

        const loadingTask =
          opened.mode === "range"
            ? pdfjsLib.getDocument({
                ...commonOptions,
                range: opened.transport,
                rangeChunkSize: opened.rangeChunkSize,
                disableRange: false,
                disableStream: true,
                disableAutoFetch: true,
              })
            : pdfjsLib.getDocument({
                ...commonOptions,
                data: opened.data,
              })

        if (opened.mode === "range") {
          rangeTransportRef.current = opened.transport
        }
        loadingTaskRef.current = loadingTask

        return loadingTask.promise
      })
      .then(async (loadedDoc) => {
        if (!loadedDoc) return
        if (cancelled || docTokenRef.current !== token) {
          void loadedDoc.loadingTask.destroy().catch(() => {})
          return
        }
        const totalPages =
          Number.isSafeInteger(loadedDoc.numPages) && loadedDoc.numPages > 0
            ? loadedDoc.numPages
            : 0
        const savedPage = loadReadingPosition(
          notebookId,
          sourceId,
          sourceVersion,
        )
        let initialPage = resolveInitialReadingPage(savedPage, totalPages)
        let nextNotice: PdfCitationNotice | null = null
        let nextCitationPage: number | null = null
        let nextCitationLabel: string | null = null
        let nextCitationContext: PdfCitationContext | null = null

        const pendingNav = citationNavRef.current
        if (
          pendingNav &&
          sourceId &&
          pendingNav.sourceId === sourceId &&
          pendingNav.navigationId !== lastHandledNavIdRef.current
        ) {
          lastHandledNavIdRef.current = pendingNav.navigationId
          if (kind === "document") {
            const docCheck = validateDocxCitationTarget({
              sourceVersion: sourceVersion ?? 0,
              targetVersion: pendingNav.sourceVersion,
              locator: pendingNav.locator,
            })
            if (docCheck.ok) {
              const label = formatLocatorLabel(pendingNav.locator)
              nextCitationLabel = label
              nextCitationContext = {
                title: label,
                subtitle: docCheck.objectLabel,
                note: "Word 文档分页随排版变化，未猜测页码；可结合下方文档预览核对原文。",
                excerpt: pendingNav.excerpt,
              }
            } else {
              nextNotice = {
                reason: docCheck.reason,
                filename: pendingNav.filename,
                locatorLabel: formatLocatorLabel(pendingNav.locator),
                excerpt: pendingNav.excerpt,
              }
              onCitationUnavailableRef.current?.({
                sourceId: pendingNav.sourceId,
                sourceVersion: pendingNav.sourceVersion,
                locator: pendingNav.locator,
                reason: docCheck.reason,
              })
            }
          } else {
            const check = validatePdfCitationTarget({
              sourceVersion: sourceVersion ?? 0,
              targetVersion: pendingNav.sourceVersion,
              locator: pendingNav.locator,
              numPages: totalPages,
              sourceKind: kind,
            })
            if (check.ok) {
              initialPage = check.page
              nextCitationPage = check.page
              nextCitationLabel =
                pendingNav.locator.kind === "slide"
                  ? `引用${formatLocatorLabel(pendingNav.locator)}`
                  : `引用第 ${check.page} 页`
              if (
                pendingNav.locator.kind === "slide" &&
                pendingNav.locator.object_kind !== "text"
              ) {
                nextCitationContext = {
                  title: formatLocatorLabel(pendingNav.locator),
                  subtitle: pendingNav.locator.object_label ?? null,
                  note: null,
                  excerpt: pendingNav.excerpt,
                }
              }
            } else {
              nextNotice = {
                reason: check.reason,
                filename: pendingNav.filename,
                locatorLabel: formatLocatorLabel(pendingNav.locator),
                excerpt: pendingNav.excerpt,
              }
              onCitationUnavailableRef.current?.({
                sourceId: pendingNav.sourceId,
                sourceVersion: pendingNav.sourceVersion,
                locator: pendingNav.locator,
                reason: check.reason,
              })
            }
          }
        }

        // Probe ONLY the initial landing page for accurate baseline page geometry
        // (avoids eager range requests for distant pages).
        let initialSize: PdfPageDimension = DEFAULT_PDF_PAGE_SIZE
        const initialDims = new Map<number, PdfPageDimension>()
        if (totalPages > 0) {
          try {
            const firstPageProxy = await loadedDoc.getPage(initialPage)
            if (cancelled || docTokenRef.current !== token) {
              try {
                firstPageProxy.cleanup()
              } catch {
                // ignore
              }
              void loadedDoc.loadingTask.destroy().catch(() => {})
              return
            }
            const vp = firstPageProxy.getViewport({ scale: 1 })
            if (vp.width > 0 && vp.height > 0) {
              initialSize = { width: vp.width, height: vp.height }
              initialDims.set(initialPage, initialSize)
            }
            loadedPagesRef.current.set(initialPage, firstPageProxy)
          } catch {
            // Fall back to default dimensions; page renderer will handle any fatal page error.
          }
        }

        if (cancelled || docTokenRef.current !== token) {
          void loadedDoc.loadingTask.destroy().catch(() => {})
          return
        }

        docRef.current = loadedDoc
        pageRef.current = initialPage
        pendingJumpPageRef.current = initialPage

        setDefaultPageSize(initialSize)
        setPageDimensions(initialDims)
        setPdfDoc(loadedDoc)
        setNumPages(totalPages)
        setPage(initialPage)
        setPageInput(String(initialPage))
        setCitationNotice(nextNotice)
        setActiveCitationPage(nextCitationPage)
        setActiveCitationLabel(nextCitationLabel)
        setCitationContext(nextCitationContext)
        setLoadingDoc(false)
        setLoadProgress(null)

        if (
          totalPages > 0 &&
          (nextCitationPage !== null ||
            (savedPage !== null && initialPage !== savedPage))
        ) {
          saveReadingPosition(notebookId, sourceId, sourceVersion, initialPage)
        }
      })
      .catch(handleLoadFailure)

    return () => {
      cancelled = true
      docTokenRef.current += 1
      stopActiveTasks()
    }
  }, [
    url,
    previewBlob,
    attempt,
    isOfficePreview,
    kind,
    notebookId,
    sourceId,
    sourceVersion,
    stopActiveTasks,
  ])

  // Synchronously align scroll position on initial page landing, zoom, fit-width resize, or mixed page sizing
  useIsomorphicLayoutEffect(() => {
    if (!pdfDoc || pageLayouts.length === 0) {
      prevLayoutsRef.current = []
      zoomAnchorRef.current = null
      return
    }
    const paddingTop = getStagePaddingTop()
    if (pendingJumpPageRef.current !== null) {
      const targetPage = clampReadingPage(
        pendingJumpPageRef.current,
        pageLayouts.length,
      )
      pendingJumpPageRef.current = null
      const targetTop = getPageTargetScrollTop(
        pageLayouts,
        targetPage,
        paddingTop,
      )
      applyProgrammaticScroll(targetTop, targetPage)
      prevLayoutsRef.current = pageLayouts
      return
    }

    const prevLayouts = prevLayoutsRef.current
    const anchor = zoomAnchorRef.current
    zoomAnchorRef.current = null
    if (prevLayouts.length === pageLayouts.length && prevLayouts !== pageLayouts) {
      const stage = stageRef.current
      const slot = anchor && stage?.querySelector<HTMLElement>(`[data-pdf-page="${anchor.page}"]`)
      if (anchor && stage && slot) {
        const rect = slot.getBoundingClientRect()
        stage.scrollLeft += rect.left + anchor.x * rect.width - anchor.point.clientX
        applyProgrammaticScroll(stage.scrollTop + rect.top + anchor.y * rect.height - anchor.point.clientY, pageRef.current)
        prevLayoutsRef.current = pageLayouts
        return
      }
      const anchoredTop = computeZoomAnchoredScrollTop(
        prevLayouts,
        pageLayouts,
        scrollTopRef.current,
        pageRef.current,
        paddingTop,
      )
      if (Math.abs(anchoredTop - scrollTopRef.current) > 1) {
        applyProgrammaticScroll(anchoredTop, pageRef.current)
      }
    }
    prevLayoutsRef.current = pageLayouts
  }, [pdfDoc, pageLayouts, getStagePaddingTop, applyProgrammaticScroll])

  // Near-viewport prioritized rendering with strict eviction & cancellation
  useEffect(() => {
    if (!pdfDoc || numPages <= 0 || renderWindow.length === 0 || rasterScale !== effectiveScale) return

    const docToken = docTokenRef.current
    const dpr = Math.min(
      typeof window !== "undefined" && window.devicePixelRatio
        ? window.devicePixelRatio
        : 1,
      2,
    )
    const targetRenderKey = `${docToken}:${rasterScale}:${dpr}`

    // 1. Evict pages outside the current near-viewport window immediately
    const evictedPages: number[] = []
    for (const [p, task] of renderTasksRef.current.entries()) {
      if (!renderWindowSet.has(p)) {
        try {
          task.cancel()
        } catch {
          // ignore
        }
        renderTasksRef.current.delete(p)
      }
    }
    for (const p of Array.from(renderedKeyMapRef.current.keys())) {
      if (!renderWindowSet.has(p)) {
        const canvas = canvasMapRef.current.get(p)
        if (canvas) clearCanvasElement(canvas)
        renderedKeyMapRef.current.delete(p)
        evictedPages.push(p)
      }
    }
    for (const [p, proxy] of Array.from(loadedPagesRef.current.entries())) {
      if (!renderWindowSet.has(p)) {
        try {
          proxy.cleanup()
        } catch {
          // ignore
        }
        loadedPagesRef.current.delete(p)
      }
    }

    if (evictedPages.length > 0) {
      setRenderedPages((prev) => {
        let changed = false
        const next = new Set(prev)
        for (const p of evictedPages) {
          if (next.delete(p)) changed = true
        }
        return changed ? next : prev
      })
    }

    const pagesToRender = renderWindow.filter(
      (p) => renderedKeyMapRef.current.get(p) !== targetRenderKey,
    )
    if (pagesToRender.length === 0) {
      return
    }

    const epoch = ++renderEpochRef.current
    let cancelled = false

    async function runRenderQueue() {
      for (const pageNum of pagesToRender) {
        if (
          cancelled ||
          renderEpochRef.current !== epoch ||
          docRef.current !== pdfDoc ||
          !renderWindowSetRef.current.has(pageNum)
        ) {
          return
        }

        // Wait for any cancelling task on this exact canvas before painting again
        const prevTask = renderTasksRef.current.get(pageNum)
        if (prevTask) {
          renderTasksRef.current.delete(pageNum)
          try {
            prevTask.cancel()
          } catch {
            // ignore
          }
          await prevTask.promise.catch(() => {})
        }

        if (
          cancelled ||
          renderEpochRef.current !== epoch ||
          docRef.current !== pdfDoc ||
          !renderWindowSetRef.current.has(pageNum)
        ) {
          return
        }

        try {
          let pdfPage = loadedPagesRef.current.get(pageNum)
          if (!pdfPage) {
            const fetched = await pdfDoc!.getPage(pageNum)
            if (
              cancelled ||
              renderEpochRef.current !== epoch ||
              docRef.current !== pdfDoc ||
              !renderWindowSetRef.current.has(pageNum)
            ) {
              try {
                fetched.cleanup()
              } catch {
                // ignore
              }
              return
            }
            loadedPagesRef.current.set(pageNum, fetched)
            pdfPage = fetched
          }

          // Update geometry only if this page differs from recorded or default dimensions
          const baseViewport = pdfPage.getViewport({ scale: 1 })
          if (baseViewport.width > 0 && baseViewport.height > 0) {
            setPageDimensions((prev) => {
              const existing = prev.get(pageNum)
              const baseline = existing ?? defaultPageSizeRef.current
              if (
                Math.abs(baseline.width - baseViewport.width) <= 0.5 &&
                Math.abs(baseline.height - baseViewport.height) <= 0.5
              ) {
                return prev
              }
              const next = new Map(prev)
              next.set(pageNum, {
                width: baseViewport.width,
                height: baseViewport.height,
              })
              return next
            })
          }

          const canvas = document.createElement("canvas")
          const ctx = canvas.getContext("2d")
          if (!ctx) continue

          const viewport = pdfPage.getViewport({ scale: rasterScale })
          const pixelRatio = Math.min(dpr, Math.sqrt(MAX_RASTER_PIXELS / (viewport.width * viewport.height)))
          canvas.width = Math.max(1, Math.floor(viewport.width * pixelRatio))
          canvas.height = Math.max(1, Math.floor(viewport.height * pixelRatio))

          const task = pdfPage.render({
            canvas,
            canvasContext: ctx,
            viewport,
            transform: pixelRatio !== 1 ? [pixelRatio, 0, 0, pixelRatio, 0, 0] : undefined,
          })
          renderTasksRef.current.set(pageNum, task)
          await task.promise
          if (renderTasksRef.current.get(pageNum) === task) {
            renderTasksRef.current.delete(pageNum)
          }

          if (
            cancelled ||
            renderEpochRef.current !== epoch ||
            docRef.current !== pdfDoc ||
            !renderWindowSetRef.current.has(pageNum)
          ) {
            return
          }

          let displayed = canvasMapRef.current.get(pageNum)
          if (!displayed && typeof window !== "undefined") {
            await new Promise<void>((resolve) => window.requestAnimationFrame(() => resolve()))
            if (
              cancelled ||
              renderEpochRef.current !== epoch ||
              docRef.current !== pdfDoc ||
              !renderWindowSetRef.current.has(pageNum)
            ) {
              canvas.width = canvas.height = 0
              return
            }
            displayed =
              canvasMapRef.current.get(pageNum) ??
              stageRef.current?.querySelector<HTMLCanvasElement>(
                `[data-pdf-page="${pageNum}"] canvas.sn-reader-page-canvas`,
              ) ??
              undefined
            if (displayed) {
              canvasMapRef.current.set(pageNum, displayed)
            }
          }
          const displayedContext = displayed?.getContext("2d")
          if (!displayed || !displayedContext) {
            canvas.width = canvas.height = 0
            continue
          }
          displayed.width = canvas.width
          displayed.height = canvas.height
          displayedContext.drawImage(canvas, 0, 0)
          displayed.dataset.rasterScale = String(rasterScale)
          canvas.width = canvas.height = 0
          renderedKeyMapRef.current.set(pageNum, targetRenderKey)
          setRenderedPages((prev) => {
            if (prev.has(pageNum)) return prev
            const next = new Set(prev)
            next.add(pageNum)
            return next
          })
        } catch (err: unknown) {
          if (
            cancelled ||
            renderEpochRef.current !== epoch ||
            docRef.current !== pdfDoc
          ) {
            return
          }
          const name = (err as { name?: string } | null)?.name
          if (
            name === "RenderingCancelledException" ||
            name === "AbortException"
          ) {
            continue
          }
          setError("页面渲染失败，请重试或下载原件。")
          return
        }
      }
    }

    void runRenderQueue()

    return () => {
      cancelled = true
      cancelAllPageRenders()
    }
  }, [
    pdfDoc,
    numPages,
    renderWindow,
    renderWindowSet,
    rasterScale,
    effectiveScale,
    cancelAllPageRenders,
  ])

  const goToPage = useCallback(
    (targetPage: number, options?: { fromCitation?: boolean }) => {
      if (loadingDoc || error || numPages <= 0 || !docRef.current) return
      const next = clampReadingPage(targetPage, numPages)
      const prev = pageRef.current
      pageRef.current = next
      setPage(next)
      setPageInput(String(next))
      if (!options?.fromCitation) {
        setActiveCitationPage(null)
        if (kind !== "document") {
          setActiveCitationLabel(null)
        }
      }
      if (stageRef.current && pageLayoutsRef.current.length > 0) {
        const paddingTop = getStagePaddingTop()
        const targetTop = getPageTargetScrollTop(
          pageLayoutsRef.current,
          next,
          paddingTop,
        )
        applyProgrammaticScroll(targetTop, next)
      } else {
        pendingJumpPageRef.current = next
      }
      if (next !== prev) {
        saveReadingPosition(notebookId, sourceId, sourceVersion, next)
      }
    },
    [
      applyProgrammaticScroll,
      error,
      getStagePaddingTop,
      kind,
      loadingDoc,
      notebookId,
      numPages,
      sourceId,
      sourceVersion,
    ],
  )

  const handleUserScrollIntent = useCallback(() => {
    programmaticScrollRef.current = null
  }, [])

  const handleStageScroll = useCallback(() => {
    const stage = stageRef.current
    if (!stage || !docRef.current || pageLayoutsRef.current.length === 0) return

    const currentScrollTop = stage.scrollTop
    scrollTopRef.current = currentScrollTop

    const processScroll = () => {
      scrollRafRef.current = null
      const liveStage = stageRef.current
      if (!liveStage || !docRef.current || pageLayoutsRef.current.length === 0) {
        return
      }
      const nextScrollTop = liveStage.scrollTop
      scrollTopRef.current = nextScrollTop
      setScrollTop((prev) =>
        Math.abs(prev - nextScrollTop) <= 1 ? prev : nextScrollTop,
      )

      const lock = programmaticScrollRef.current
      const now =
        typeof performance !== "undefined" ? performance.now() : Date.now()
      if (
        lock &&
        now < lock.expiresAt &&
        Math.abs(nextScrollTop - lock.targetScrollTop) <= 8
      ) {
        return
      }
      if (lock) {
        programmaticScrollRef.current = null
      }

      const paddingTop = getStagePaddingTop()
      const visible = computeVisiblePage(
        pageLayoutsRef.current,
        nextScrollTop,
        liveStage.clientHeight,
        paddingTop,
      )
      if (visible !== pageRef.current) {
        pageRef.current = visible
        setPage(visible)
        if (
          typeof document === "undefined" ||
          document.activeElement !== pageInputRef.current
        ) {
          setPageInput(String(visible))
        }
        if (
          activeCitationPageRef.current !== null &&
          activeCitationPageRef.current !== visible
        ) {
          setActiveCitationPage(null)
          if (kind !== "document") {
            setActiveCitationLabel(null)
          }
        }
        saveReadingPosition(notebookId, sourceId, sourceVersion, visible)
      }
    }

    if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
      if (scrollRafRef.current === null) {
        scrollRafRef.current = window.requestAnimationFrame(processScroll)
      }
    } else {
      processScroll()
    }
  }, [getStagePaddingTop, kind, notebookId, sourceId, sourceVersion])

  useEffect(() => {
    if (!citationNavigation) {
      setCitationNotice(null)
      setActiveCitationPage(null)
      setActiveCitationLabel(null)
      setCitationContext(null)
      return
    }
    if (
      !sourceId ||
      citationNavigation.sourceId !== sourceId ||
      citationNavigation.navigationId === lastHandledNavIdRef.current
    ) {
      return
    }
    if (error) {
      lastHandledNavIdRef.current = citationNavigation.navigationId
      const reason = isOfficePreview
        ? "无法加载文档分页预览，以下为保留的原文定位与摘录，仍可下载原件。"
        : "无法读取原件文档，以下为保留的历史摘录。"
      setCitationNotice({
        reason,
        filename: citationNavigation.filename,
        locatorLabel: formatLocatorLabel(citationNavigation.locator),
        excerpt: citationNavigation.excerpt,
      })
      setCitationContext(null)
      onCitationUnavailableRef.current?.({
        sourceId: citationNavigation.sourceId,
        sourceVersion: citationNavigation.sourceVersion,
        locator: citationNavigation.locator,
        reason,
      })
      return
    }
    if (loadingDoc || !pdfDoc || numPages <= 0) {
      return
    }
    lastHandledNavIdRef.current = citationNavigation.navigationId
    if (kind === "document") {
      const docCheck = validateDocxCitationTarget({
        sourceVersion: sourceVersion ?? 0,
        targetVersion: citationNavigation.sourceVersion,
        locator: citationNavigation.locator,
      })
      if (docCheck.ok) {
        const label = formatLocatorLabel(citationNavigation.locator)
        setCitationNotice(null)
        setActiveCitationPage(null)
        setActiveCitationLabel(label)
        setCitationContext({
          title: label,
          subtitle: docCheck.objectLabel,
          note: "Word 文档分页随排版变化，未猜测页码；可结合下方文档预览核对原文。",
          excerpt: citationNavigation.excerpt,
        })
      } else {
        setActiveCitationPage(null)
        setActiveCitationLabel(null)
        setCitationContext(null)
        setCitationNotice({
          reason: docCheck.reason,
          filename: citationNavigation.filename,
          locatorLabel: formatLocatorLabel(citationNavigation.locator),
          excerpt: citationNavigation.excerpt,
        })
        onCitationUnavailableRef.current?.({
          sourceId: citationNavigation.sourceId,
          sourceVersion: citationNavigation.sourceVersion,
          locator: citationNavigation.locator,
          reason: docCheck.reason,
        })
      }
      return
    }
    const check = validatePdfCitationTarget({
      sourceVersion: sourceVersion ?? 0,
      targetVersion: citationNavigation.sourceVersion,
      locator: citationNavigation.locator,
      numPages,
      sourceKind: kind,
    })
    if (check.ok) {
      setCitationNotice(null)
      setActiveCitationPage(check.page)
      setActiveCitationLabel(
        citationNavigation.locator.kind === "slide"
          ? `引用${formatLocatorLabel(citationNavigation.locator)}`
          : `引用第 ${check.page} 页`,
      )
      if (
        citationNavigation.locator.kind === "slide" &&
        citationNavigation.locator.object_kind !== "text"
      ) {
        setCitationContext({
          title: formatLocatorLabel(citationNavigation.locator),
          subtitle: citationNavigation.locator.object_label ?? null,
          note: null,
          excerpt: citationNavigation.excerpt,
        })
      } else {
        setCitationContext(null)
      }
      goToPage(check.page, { fromCitation: true })
    } else {
      setActiveCitationPage(null)
      setActiveCitationLabel(null)
      setCitationContext(null)
      setCitationNotice({
        reason: check.reason,
        filename: citationNavigation.filename,
        locatorLabel: formatLocatorLabel(citationNavigation.locator),
        excerpt: citationNavigation.excerpt,
      })
      onCitationUnavailableRef.current?.({
        sourceId: citationNavigation.sourceId,
        sourceVersion: citationNavigation.sourceVersion,
        locator: citationNavigation.locator,
        reason: check.reason,
      })
    }
  }, [
    citationNavigation,
    error,
    goToPage,
    isOfficePreview,
    kind,
    loadingDoc,
    numPages,
    pdfDoc,
    sourceId,
    sourceVersion,
  ])

  const zoomIn = useCallback(() => {
    const base = effectiveScaleRef.current
    const next =
      ZOOM_LEVELS.find((level) => level > base + 0.001) ??
      ZOOM_LEVELS[ZOOM_LEVELS.length - 1]
    applyManualZoom(next)
  }, [applyManualZoom])

  const zoomOut = useCallback(() => {
    const base = effectiveScaleRef.current
    let next: number = ZOOM_LEVELS[0]
    for (let i = ZOOM_LEVELS.length - 1; i >= 0; i -= 1) {
      if (ZOOM_LEVELS[i] < base - 0.001) {
        next = ZOOM_LEVELS[i]
        break
      }
    }
    applyManualZoom(next)
  }, [applyManualZoom])

  const resetZoom = useCallback(() => {
    applyManualZoom(1)
  }, [applyManualZoom])

  const nativeZoomController = useMemo(
    () => ({
      kind: "pdf" as const,
      zoomIn: () => {
        if (zoomStatusRef.current !== "ready") return
        zoomIn()
      },
      zoomOut: () => {
        if (zoomStatusRef.current !== "ready") return
        zoomOut()
      },
      reset: () => {
        if (zoomStatusRef.current !== "ready") return
        resetZoom()
      },
      getScale: () => effectiveScaleRef.current,
      setScale: (targetScale: number) => {
        if (zoomStatusRef.current !== "ready") return
        applyManualZoom(targetScale)
      },
      wheelZoom: (delta: number, point: ZoomPoint) => {
        const next = effectiveScaleRef.current * wheelZoomFactor(delta)
        applyManualZoom(Math.round(next * 1000) / 1000, point)
      },
      getStatus: () => zoomStatusRef.current,
      getReportedZoom: () =>
        zoomModeRef.current === "fit-width"
          ? "fit-width"
          : String(effectiveScaleRef.current),
    }),
    [applyManualZoom, resetZoom, zoomIn, zoomOut],
  )

  useRegisterTabNativeZoom(
    nativeZoomController,
    zoomMode === "fit-width" ? "fit-width" : String(scale),
    zoomStatus,
  )

  const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.ctrlKey || event.metaKey || event.altKey) {
      return
    }
    const target = event.target as HTMLElement | null
    if (
      target &&
      (target.tagName === "INPUT" ||
        target.tagName === "SELECT" ||
        target.tagName === "TEXTAREA")
    ) {
      return
    }
    if (event.key === "ArrowLeft" || event.key === "PageUp") {
      event.preventDefault()
      goToPage(pageRef.current - 1)
    } else if (event.key === "ArrowRight" || event.key === "PageDown") {
      event.preventDefault()
      goToPage(pageRef.current + 1)
    } else if (event.key === "Home") {
      event.preventDefault()
      goToPage(1)
    } else if (event.key === "End" && numPages > 0) {
      event.preventDefault()
      goToPage(numPages)
    } else if (event.key === "+" || event.key === "=") {
      event.preventDefault()
      zoomIn()
    } else if (event.key === "-") {
      event.preventDefault()
      zoomOut()
    } else if (event.key === "0") {
      event.preventDefault()
      resetZoom()
    }
  }

  const commitPageInput = () => {
    const parsed = Number.parseInt(pageInput.trim(), 10)
    if (Number.isNaN(parsed)) {
      setPageInput(String(pageRef.current))
      return
    }
    goToPage(parsed)
  }

  const effectiveToolbarWidth = toolbarWidth / uiScale
  const isCompactTier = effectiveToolbarWidth < 660
  const isNarrowTier = effectiveToolbarWidth < 480

  // Match the actual text layer only after the existing page and version checks.
  // Retain the page-only marker for image scans, rotated text or missing excerpts.
  const [citeBoxes,setCiteBoxes]=useState<{left:number;top:number;width:number;height:number}[]>([])
  useEffect(()=>{
    setCiteBoxes([])
    if (!pdfDoc || !activeCitationPage || !citationNavigation?.excerpt ||
        !stageRef.current?.closest("[data-fusion]:not([data-fusion=desktop])")) return
    const clean=(s:string)=>s.normalize("NFKC").replace(/\s+/gu,"").toLowerCase()
    const excerpt=clean(citationNavigation.excerpt)
    const terms=(citationNavigation.matchTerms??[]).map(clean).filter(t=>t.length>=2)
    let cancelled=false
    void pdfDoc.getPage(activeCitationPage).then(async pdf=>{
      const viewport=pdf.getViewport({scale:1})
      if (viewport.rotation || cancelled) return
      const text=await pdf.getTextContent()
      if(cancelled)return
      const matches=[]
      for(const item of text.items){
        if(!("str" in item) || item.transform[1] || item.transform[2])continue
        const str=clean(item.str)
        if(str.length<3 || !(excerpt.includes(str) || (excerpt.length>=6 && str.includes(excerpt))))continue
        const [x,y]=viewport.convertToViewportPoint(item.transform[4],item.transform[5])
        if(!Number.isFinite(x+y+item.width+item.height) || item.height<=0)continue
        matches.push({left:x/viewport.width,top:(y-item.height*.85)/viewport.height,
          width:item.width/viewport.width,height:item.height/viewport.height,
          score:terms.filter(t=>str.includes(t)).length})
      }
      const best=Math.max(0,...matches.map(m=>m.score))
      setCiteBoxes(matches.filter(m=>m.score===best).slice(0,8))
    }).catch(()=>{ /* Page navigation remains available without a text layer. */ })
    return ()=>{cancelled=true}
  },[pdfDoc,activeCitationPage,citationNavigation])
  useIsomorphicLayoutEffect(()=>{
    const stage=stageRef.current
    if(!stage || !pdfDoc)return
    let pending:typeof zoomAnchorRef.current=null
    return attachDocumentPinch(stage,{
      begin(clientX,clientY){
        rememberZoomAnchor({clientX,clientY})
        // Page sizes can finish loading while fingers are down. Keep the
        // gesture anchor private until the final layout consumes it.
        pending=zoomAnchorRef.current
        zoomAnchorRef.current=null
        return {scale:effectiveScaleRef.current,min:Math.min(effectiveScaleRef.current,ZOOM_LEVELS[0]),max:ZOOM_LEVELS[ZOOM_LEVELS.length-1]}
      },
      commit(next,clientX,clientY){
        const anchor=pending
        pending=null
        if(!anchor)return
        anchor.point={clientX,clientY}
        pendingJumpPageRef.current=null
        if(next===effectiveScaleRef.current){
          const slot=stage.querySelector<HTMLElement>('[data-pdf-page="'+anchor.page+'"]')
          if(slot){
            const r=slot.getBoundingClientRect()
            stage.scrollLeft+=r.left+anchor.x*r.width-clientX
            applyProgrammaticScroll(stage.scrollTop+r.top+anchor.y*r.height-clientY,anchor.page)
          }
          zoomAnchorRef.current=null
          return
        }
        // One layout commit. The existing layout effect restores the page
        // anchor before paint and the raster scheduler redraws the settled view.
        zoomAnchorRef.current=anchor
        flushSync(()=>{setZoomMode("manual");setScale(next)})
      }
    })
  },[pdfDoc,rememberZoomAnchor,applyProgrammaticScroll])
  const [flow,setFlow]=useState(false)
  const [flowTurnDir, setFlowTurnDir] = useState<"next" | "prev" | null>(null)
  const prevFlowPageRef = useRef(page)
  useEffect(() => {
    if (!flow) {
      setFlowTurnDir(null)
    } else if (page !== prevFlowPageRef.current) {
      setFlowTurnDir(page > prevFlowPageRef.current ? "next" : "prev")
    }
    prevFlowPageRef.current = page
  }, [flow, page])

  const flowSwipe = useSwipePager({
    enabled: flow && numPages > 1,
    canPrev: page > 1,
    canNext: page < numPages,
    allowMouseDrag: false,
    getDragTarget: (el) => el.querySelector<HTMLElement>("[data-document-layer]"),
    maxDragOffset: 100,
    dragFade: 0.14,
    onTurn: (delta) => {
      const nextPage = page + delta
      if (nextPage < 1 || nextPage > numPages) return
      setFlowTurnDir(delta > 0 ? "next" : "prev")
      goToPage(nextPage)
    },
  })

  const bindFlowRef = useCallback(
    (node: HTMLElement | null) => {
      flowSwipe.ref(node)
      const cleanPinch = documentPinch(node)
      return () => {
        flowSwipe.ref(null)
        cleanPinch?.()
      }
    },
    [flowSwipe.ref],
  )
  const pdfFlowPref = useContext(PdfFlowPrefContext)
  const [localFlowSize,setLocalFlowSize]=useState(DEFAULT_PDF_FLOW_SIZE)
  const flowSize = pdfFlowPref ? pdfFlowPref.flowSize : localFlowSize
  const setFlowSize = useCallback((next: number) => {
    const clamped = clampPdfFlowSize(next)
    if (pdfFlowPref) pdfFlowPref.setFlowSize(clamped)
    else setLocalFlowSize(clamped)
  }, [pdfFlowPref])
  const [pageText,setPageText]=useState("")
  useEffect(()=>{
    if (!flow || !pdfDoc) return
    let cancelled=false
    setPageText("正在读取文字…")
    void pdfDoc.getPage(page).then(p=>p.getTextContent()).then(content=>{
      if (cancelled) return
      const text=content.items.map(item=>"str" in item ? item.str+(item.hasEOL?"\n":" ") : "").join("").trim()
      setPageText(text || "本页没有可提取的文字，请返回原页。扫描件需要先做文字识别。")
    }).catch(()=>{if(!cancelled)setPageText("无法提取本页文字，请返回原页。")})
    return ()=>{cancelled=true}
  },[pdfDoc,page,flow])
  function cropMargins(){
    const canvas=canvasMapRef.current.get(page)
    if(!canvas || !renderedPages.has(page)) return
    // Downsample just for measuring the nonwhite bounds. The original page
    // is still rendered by PDF.js, so large text remains crisp.
    const sample=document.createElement("canvas")
    sample.width=256
    sample.height=256
    const ctx=sample.getContext("2d")
    if(!ctx)return
    ctx.fillStyle="white"
    ctx.fillRect(0,0,256,256)
    ctx.drawImage(canvas,0,0,256,256)
    const data=ctx.getImageData(0,0,256,256).data
    let left=255,right=0
    for(let i=0;i<data.length;i+=4){
      if(Math.min(data[i],data[i+1],data[i+2])>225)continue
      left=Math.min(left,(i/4)%256)
      right=Math.max(right,(i/4)%256)
    }
    const fraction=Math.min(1,Math.max(.4,(right-left+10)/256))
    if(right<=left)return
    const width=canvas.getBoundingClientRect().width
    if(width<=0)return
    applyManualZoom(effectiveScaleRef.current*viewportSize.width/(width*fraction))
    requestAnimationFrame(()=>{
      const stage=stageRef.current
      if(stage)stage.scrollLeft=Math.max(0,stage.scrollWidth*((left+right)/512)-stage.clientWidth/2)
    })
  }
  const isDefaultZoom = zoomMode === "manual" && scale === 1
  const canZoomIn =
    !loadingDoc && effectiveScale < ZOOM_LEVELS[ZOOM_LEVELS.length - 1] - 0.001
  const canZoomOut = !loadingDoc && effectiveScale > ZOOM_LEVELS[0] + 0.001
  const isActivePageRendering =
    !loadingDoc && numPages > 0 && !renderedPages.has(page)

  const showCitationPill =
    activeCitationLabel !== null &&
    (kind === "document" || activeCitationPage === page)

  return (
    <div className="sn-reader-pdf" onKeyDown={handleKeyDown}>
      <div
        ref={toolbarRef}
        className={`sn-reader-toolbar${showCitationPill ? " has-citation" : ""}`}
        role="toolbar"
        aria-label="PDF 阅读控制"
      >
        <div className="sn-reader-file-meta">
          <SourceKindIcon kind={kind} size={16} />
          <h2 className="sn-reader-filename" title={filename}>
            {filename}
          </h2>
          {showCitationPill && (
            <span
              className="sn-reader-citation-pill"
              data-testid="reader-citation-located"
            >
              {activeCitationLabel}
            </span>
          )}
        </div>

        <div className="sn-reader-toolbar-group">
          <HeaderFold surface="pdf" />
          {typeof extraToolbarControls==="function"?extraToolbarControls(pdfDoc):extraToolbarControls}
          <button
            type="button"
            className="sn-reader-btn"
            disabled={loadingDoc || numPages <= 0 || page <= 1}
            onClick={() => goToPage(pageRef.current - 1)}
            title="上一页" aria-label="上一页"
          >
            <ChevronLeft size={16} />
          </button>
          <form
            className="sn-reader-page-form"
            onSubmit={(e) => {
              e.preventDefault()
              commitPageInput()
            }}
          >
            <label className="sn-reader-page-label">
              {!isNarrowTier && <span>第</span>}
              <input
                ref={pageInputRef}
                type="number"
                className="sn-reader-page-input"
                min={1}
                max={numPages || 1}
                value={pageInput}
                disabled={loadingDoc || numPages <= 0}
                aria-label="当前页码"
                onChange={(e) => setPageInput(e.target.value)}
                onBlur={commitPageInput}
              />
              <span className="sn-mono">
                / {numPages > 0 ? numPages : "-"}
                {!isNarrowTier ? " 页" : ""}
              </span>
            </label>
          </form>
          <button
            type="button"
            className="sn-reader-btn"
            disabled={loadingDoc || numPages <= 0 || page >= numPages}
            onClick={() => goToPage(pageRef.current + 1)}
            title="下一页" aria-label="下一页"
          >
            <ChevronRight size={16} />
          </button>

          {!isCompactTier && (
            <div className="pdf-zoom-tools">
              <span className="sn-reader-sep" aria-hidden="true" />
              <button
                type="button"
                className="sn-reader-btn"
                disabled={!canZoomOut}
                onClick={zoomOut}
                title="缩小" aria-label="缩小"
              >
                <Minus size={16} />
              </button>
              <Choice
                className="sn-reader-select"
                aria-label="缩放比例"
                disabled={loadingDoc}
                value={zoomMode === "fit-width" ? "fit-width" : String(scale)}
                onChange={(e) => {
                  if (e.target.value === "fit-width") {
                    setZoomMode("fit-width")
                  } else {
                    applyManualZoom(Number(e.target.value))
                  }
                }}
              >
                <option value="fit-width">适应宽度</option>
                {!(ZOOM_LEVELS as readonly number[]).includes(scale) && (
                  <option value={String(scale)}>{Math.round(scale * 100)}%</option>
                )}
                {ZOOM_LEVELS.map((level) => (
                  <option key={level} value={String(level)}>
                    {Math.round(level * 100)}%
                  </option>
                ))}
              </Choice>
              <button
                type="button"
                className="sn-reader-btn"
                disabled={!canZoomIn}
                onClick={zoomIn}
                title="放大" aria-label="放大"
              >
                <Plus size={16} />
              </button>
              {!isDefaultZoom && (
                <button
                  type="button"
                  className="sn-reader-btn"
                  disabled={loadingDoc}
                  onClick={resetZoom}
                  aria-label="重置缩放"
                >
                  100%
                </button>
              )}
              <WorkspaceLink
                className="sn-reader-btn sn-reader-link-btn"
                href={downloadUrl}
                download={filename}
              >
                <IconDownload size={14} />
                <span>下载原件</span>
              </WorkspaceLink>
            </div>
          )}

          {isCompactTier && (
            <div className="sn-reader-more-wrap" ref={menuWrapRef}>
              <button
                type="button"
                className="sn-reader-btn sn-reader-more-btn"
                aria-haspopup="menu"
                aria-expanded={moreOpen}
                aria-label="更多阅读操作"
                onClick={() => setMoreOpen((open) => !open)}
              >
                <IconMore size={15} />
                {!isNarrowTier && <span>更多</span>}
              </button>
              {moreOpen && (
                <div
                  className="sn-reader-more-menu"
                  role="menu"
                  aria-label="PDF 更多操作"
                >
                  <button
                    type="button"
                    role="menuitem"
                    className={`sn-reader-menu-item${zoomMode === "fit-width" ? " is-active" : ""}`}
                    disabled={loadingDoc}
                    onClick={() => {
                      setZoomMode("fit-width")
                      setMoreOpen(false)
                    }}
                  >
                    <span>适应宽度</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="sn-reader-menu-item"
                    disabled={!canZoomIn}
                    onClick={() => {
                      zoomIn()
                      setMoreOpen(false)
                    }}
                  >
                    <span>放大 ({Math.round(effectiveScale * 100)}%)</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="sn-reader-menu-item"
                    disabled={!canZoomOut}
                    onClick={() => {
                      zoomOut()
                      setMoreOpen(false)
                    }}
                  >
                    <span>缩小</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="sn-reader-menu-item"
                    disabled={loadingDoc || isDefaultZoom}
                    onClick={() => {
                      resetZoom()
                      setMoreOpen(false)
                    }}
                  >
                    <span>重置缩放 100%</span>
                  </button>
                  <WorkspaceLink
                    role="menuitem"
                    className="sn-reader-menu-item"
                    href={downloadUrl}
                    download={filename}
                    onClick={() => setMoreOpen(false)}
                  >
                    <IconDownload size={14} />
                    <span>下载原件</span>
                  </WorkspaceLink>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {citationContext && !citationNotice && (
        <div
          className="sn-reader-evidence-context"
          role="region"
          aria-label="引用定位上下文"
          data-testid="reader-citation-context"
        >
          <div className="sn-reader-evidence-context-head">
            <div className="sn-reader-evidence-context-title">
              <strong>{citationContext.title}</strong>
              {citationContext.subtitle && (
                <span className="sn-reader-evidence-context-label">
                  {citationContext.subtitle}
                </span>
              )}
            </div>
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setCitationContext(null)}
            >
              收起
            </button>
          </div>
          {citationContext.note && (
            <p className="sn-reader-evidence-context-note">
              {citationContext.note}
            </p>
          )}
          <SafePlainMathContent
            as="blockquote"
            content={citationContext.excerpt}
            className="sn-reader-citation-excerpt"
          />
        </div>
      )}

      {citationNotice && (
        <div
          className="sn-reader-citation-banner"
          role="status"
          data-testid="reader-citation-unavailable"
        >
          <div className="sn-reader-citation-banner-head">
            <div className="sn-reader-citation-banner-title">
              <strong>原文位置不可用</strong>
              <span className="sn-reader-citation-banner-meta">
                {citationNotice.filename} · {citationNotice.locatorLabel}
              </span>
            </div>
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setCitationNotice(null)}
            >
              收起
            </button>
          </div>
          <p className="sn-reader-citation-banner-reason">
            {citationNotice.reason}
          </p>
          <SafePlainMathContent
            as="blockquote"
            content={citationNotice.excerpt}
            className="sn-reader-citation-excerpt"
          />
        </div>
      )}

      {error ? (
        <div className="sn-reader-state sn-reader-error" role="alert">
          <p data-testid="pdf-preview-error-message">{error}</p>
          {getPreviewIndexNote(indexStatus) && (
            <p
              className="sn-reader-error-note"
              data-testid="pdf-preview-index-note"
            >
              {getPreviewIndexNote(indexStatus)}
            </p>
          )}
          <div className="sn-reader-actions">
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setAttempt((n) => n + 1)}
            >
              重试
            </button>
            <WorkspaceLink
              className="sn-reader-btn sn-reader-link-btn"
              href={downloadUrl}
              download={filename}
            >
              下载原件
            </WorkspaceLink>
          </div>
        </div>
      ) : (
        <div className="sn-reader-stage-wrap">
          <div className="fusion-pdf-actions">
            <button type="button" disabled={!pdfDoc} onClick={()=>setFlow(v=>!v)}>{flow?"回到原页":"文字重排"}</button>
            {flow ? (
              <TypographyRangeControl
                variant="inline"
                label="字号"
                rangeAriaLabel="重排字号"
                inputAriaLabel="重排字号数值"
                value={flowSize}
                min={MIN_READING_SIZE}
                max={MAX_READING_SIZE}
                sliderStep={1}
                keyboardStep={1}
                largeStep={2}
                decimals={0}
                unit="px"
                testIdPrefix="pdf-reflow-size"
                onChange={setFlowSize}
              />
            ) : (
              <button type="button" disabled={isActivePageRendering} onClick={cropMargins}>裁白边</button>
            )}
          </div>
          {flow && <article key={page} ref={bindFlowRef} className="fusion-pdf-text" data-turn-dir={flowTurnDir ?? undefined} style={{fontSize:flowSize}}>
            <button type="button" onClick={()=>{setFlow(false);goToPage(page)}}>原件第 {page} 页 ↗</button>
            <p data-document-layer>{pageText}</p>
          </article>}
          {(loadingDoc || isActivePageRendering) && (
            <HotPreview path={url}><div
              className={`sn-reader-inline-status${numPages > 0 ? " is-overlay" : ""}`}
              role="status"
              data-testid="pdf-loading-status"
            >
              {loadingDoc
                ? (() => {
                    const base = isOfficePreview
                      ? "正在转换或读取预览 PDF…"
                      : "正在读取 PDF 文档…"
                    if (
                      loadProgress &&
                      loadProgress.loaded > 0 &&
                      loadProgress.percent !== null
                    ) {
                      const sizeInfo = loadProgress.total
                        ? `${formatFileSize(loadProgress.loaded)} / ${formatFileSize(loadProgress.total)}`
                        : formatFileSize(loadProgress.loaded)
                      return `${base} ${loadProgress.percent}%（${sizeInfo}）`
                    }
                    return base
                  })()
                : "正在渲染页面…"}
            </div></HotPreview>
          )}
          <div
            ref={stageRef}
            className="sn-reader-canvas-stage"
            data-pdf-scroll-mode="continuous"
            tabIndex={0}
            role="region"
            aria-label={`${filename} PDF 预览画布，可连续滚动或用方向键翻页`}
            onScroll={handleStageScroll}
            onWheel={handleUserScrollIntent}
            onDoubleClick={e=>{
              if(e.currentTarget.closest("[data-fusion=desktop]") || (e.target as Element).closest("button,textarea,input,[data-testid^=pdf-annotation-layer]"))return
              window.getSelection()?.removeAllRanges()
              const current=pageRef.current
              zoomAnchorRef.current=null
              if(zoomMode==="fit-width")goToPage(current)
              else pendingJumpPageRef.current=current
              e.currentTarget.scrollLeft=0
              setZoomMode("fit-width")
            }}
            onTouchMove={handleUserScrollIntent}
            onPointerDown={handleUserScrollIntent}
          >
            {pageLayouts.length > 0 && (
              <div ref={stackRef} className="sn-reader-pages-stack">
                {pageLayouts.map((layout) => {
                  const inWindow = renderWindowSet.has(layout.page)
                  const isActive = layout.page === page
                  const isRendered = renderedPages.has(layout.page)
                  return (
                    <div
                      key={layout.page}
                      className="sn-reader-page-slot"
                      data-pdf-page={layout.page}
                      data-active-page={isActive ? "true" : undefined}
                      data-in-render-window={inWindow ? "true" : "false"}
                      data-rendered={isRendered ? "true" : "false"}
                      style={{
                        width: `${layout.width}px`,
                        height: `${layout.height}px`,
                      }}
                    >
                      {inWindow && (
                        <canvas
                          ref={getCanvasRefCallback(layout.page)}
                          className={`sn-reader-page-canvas${isActive ? " sn-reader-canvas" : ""}`}
                          aria-label={`${filename} 第 ${layout.page} 页`}
                          style={{
                            width: `${layout.width}px`,
                            height: `${layout.height}px`,
                          }}
                        />
                      )}
                      {inWindow && isRendered && layout.page===activeCitationPage && citeBoxes.map((box,index)=>
                        <span aria-hidden="true" key={index} className="fusion-pdf-match" style={{
                          left:box.left*100+"%",top:box.top*100+"%",height:box.height*100+"%",width:box.width*100+"%"
                        }}/>
                      )}
                      {inWindow && isRendered && pdfDoc && <SelectablePage doc={pdfDoc} page={layout.page} scale={effectiveScale}/>}
                      {inWindow && isRendered && renderPageOverlay?.(layout.page)}
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
