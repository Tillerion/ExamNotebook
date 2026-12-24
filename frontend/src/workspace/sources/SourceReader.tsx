import { attachDocumentPinch, documentPinch } from "../documentPinch"
import { flushSync } from "react-dom"
import { onResume, recovered, useRecovery } from "../../cloud/drafts"
import { account, gateway, remote } from "../../cloud/client"
import { desktopControls, requestDesktopSourceLocal } from "../../cloud/desktopHost"
import { WorkspaceImage, WorkspaceLink } from "../../cloud/Media"
import {
  lazy,
  Suspense,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react"
import { ExternalLink } from "lucide-react"
import {
  IconClose,
  IconDownload,
  IconFitWindow,
  IconMore,
  IconZoomIn,
  IconZoomOut,
  SourceKindIcon,
} from "../icons"
import {
  type TabNativeZoomStatus,
  useClaimTabNativeZoom,
  useRegisterTabNativeZoom,
} from "../tabs/tabZoomContext"
import { snapScaleToLevels } from "../tabs/tabZoomModel"
import { useWorkspaceScale } from "../workspaceScaleContext"
import { SafePlainMathContent } from "../markdown/SafeMarkdownContent"
import {
  formatFileSize,
  formatLocatorLabel,
  normalizeIndexStatus,
  splitPhysicalLines,
  validateAssetCitationTarget,
  validateTextCitationTarget,
} from "./formatters"
import { MarkdownViewer } from "./MarkdownViewer"
import { EpubChapterViewer } from "./EpubChapterViewer"
import { HtmlSandboxFrame } from "../forge/HtmlSandboxFrame"
import {
  getInteractiveHtmlArtifact,
  getInteractiveHtmlPreviewUrl,
} from "../forge/forgeApi"
import {
  PdfAnnotationToolbar,
  PdfPageAnnotationOverlay,
  usePdfAnnotations,
} from "./PdfAnnotationLayer"
import { highlightEvidenceText } from "../markdown/evidenceHighlights"
import {
  beginSourcesListFetch,
  findCachedSource,
  getCachedSources,
  setCachedSources,
  subscribeSourcesCache,
} from "./sourceCache"
import { dispatchNotesUpdated } from "../journal/noteEvents"
import {
  describeError,
  WorkspaceRequestError,
  uploadSource,
  fetchSourceText,
  listSources,
  openSourceLocally,
  sourceAssetUrl,
  sourceFileUrl,
  sourcePreviewStreamUrl,
  syncSourceLocalEdits,
  updateSourceContent,
} from "./sourcesApi"
import { SpreadsheetViewer } from "./SpreadsheetViewer"
import type {
  CitationNavigationTarget,
  CitationUnavailableDetail,
  SourceItem,
  SourceKind,
  SourceReaderProps,
} from "./types"
import "./sources.css"
import "../obsidian/obsidian.css"

const LazyPdfCanvasViewer = lazy(() => import("./PdfCanvasViewer"))
const LazyMarkdownEditor = lazy(() => import("../markdown/MarkdownEditor"))

export const MAX_MARKDOWN_PREVIEW_BYTES = 2 * 1024 * 1024
export const MAX_TEXT_PREVIEW_BYTES = 8 * 1024 * 1024

const IMAGE_ZOOM_LEVELS = [0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4] as const
const IMAGE_ZOOM_MIN = IMAGE_ZOOM_LEVELS[0]
const IMAGE_ZOOM_MAX = IMAGE_ZOOM_LEVELS[IMAGE_ZOOM_LEVELS.length - 1]

interface TextCitationNotice {
  reason: string
  filename: string
  locatorLabel: string
  excerpt: string
}

function CitationUnavailableBanner({
  filename,
  locatorLabel,
  reason,
  excerpt,
  onDismiss,
}: {
  filename: string
  locatorLabel: string
  reason: string
  excerpt: string
  onDismiss?: () => void
}) {
  return (
    <div
      className="sn-reader-citation-banner"
      role="status"
      data-testid="reader-citation-unavailable"
    >
      <div className="sn-reader-citation-banner-head">
        <div className="sn-reader-citation-banner-title">
          <strong>原文位置不可用</strong>
          <span className="sn-reader-citation-banner-meta">
            {filename} · {locatorLabel}
          </span>
        </div>
        {onDismiss && (
          <button type="button" className="sn-reader-btn" onClick={onDismiss}>
            收起
          </button>
        )}
      </div>
      <p className="sn-reader-citation-banner-reason">{reason}</p>
      <SafePlainMathContent
        as="blockquote"
        content={excerpt}
        className="sn-reader-citation-excerpt"
      />
    </div>
  )
}

function TextContentViewer({
  notebookId,
  sourceId,
  sourceVersion: currentVersion,
  kind,
  size: currentSize,
  filename,
  downloadUrl,
  editable = true,
  obsidianLink,
  citationNavigation,
  onCitationUnavailable,
  onDirtyChange,
}: {
  notebookId: string
  sourceId: string
  sourceVersion: number
  kind: "text" | "markdown"
  size: number
  filename: string
  downloadUrl: string
  editable?: boolean
  obsidianLink?: SourceItem["obsidian_link"]
  citationNavigation?: CitationNavigationTarget | null
  onDirtyChange?: (dirty: boolean) => void
  onCitationUnavailable?: (detail: CitationUnavailableDetail) => void
}) {
  // Keep the exact revision being edited while the notes panel or chat updates the mirror.
  const draftKey = "source:"+notebookId+":"+sourceId
  const restore = useRef(recovered<{version:number; size:number; text:string}>(draftKey))
  const [editBase, setEditBase] = useState<{ version: number; size: number } | null>(restore.current)
  const [conflict, setConflict] = useState<SourceItem | null>(null)
  const sourceVersion = editBase?.version ?? currentVersion
  const size = editBase?.size ?? currentSize
  const maxPreviewBytes =
    kind === "markdown" ? MAX_MARKDOWN_PREVIEW_BYTES : MAX_TEXT_PREVIEW_BYTES
  const maxPreviewLabel = kind === "markdown" ? "2 MiB" : "8 MiB"
  const exceedsBudget = Number.isFinite(size) && size > maxPreviewBytes

  const [content, setContent] = useState<string | null>(null)
  const [draftContent, setDraftContent] = useState<string>("")
  const [savingEdit, setSavingEdit] = useState(false)
  const [saveNotice, setSaveNotice] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [loading, setLoading] = useState(() => !exceedsBudget)
  const [error, setError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [viewMode, setViewMode] = useState<"rendered" | "lines" | "edit">("rendered")
  const [highlightRange, setHighlightRange] = useState<{
    start: number
    end: number
    matchTerms?: readonly string[]
  } | null>(null)
  const [citationNotice, setCitationNotice] =
    useState<TextCitationNotice | null>(null)
  const [scrollSeq, setScrollSeq] = useState(0)

  const lastHandledNavIdRef = useRef<number | null>(null)
  const lineRefs = useRef<Map<number, HTMLLIElement>>(new Map())
  const pendingScrollLineRef = useRef<number | null>(null)
  const onCitationUnavailableRef = useRef(onCitationUnavailable)
  onCitationUnavailableRef.current = onCitationUnavailable

  useEffect(() => {
    if (exceedsBudget) {
      setContent(null)
      setError(null)
      setLoading(false)
      return
    }

    const controller = new AbortController()
    setContent(null)
    setError(null)
    setLoading(true)

    void fetchSourceText(notebookId, sourceId, controller.signal)
      .then((text) => {
        if (controller.signal.aborted) return
        setContent(text)
        setDraftContent(restore.current?.text ?? text)
        if (restore.current) {
          setViewMode("edit")
          if (restore.current.text === text) setEditBase(null)
          restore.current = null
        }
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setLoading(false)
        setError(describeError(err, "读取文本内容失败。"))
      })

    return () => controller.abort()
  }, [notebookId, sourceId, sourceVersion, attempt, exceedsBudget])

  const physicalLines = useMemo(
    () => (content !== null ? splitPhysicalLines(content) : []),
    [content],
  )

  useEffect(() => {
    if (!citationNavigation) {
      setHighlightRange(null)
      setCitationNotice(null)
      return
    }
    if (
      citationNavigation.sourceId !== sourceId ||
      citationNavigation.navigationId === lastHandledNavIdRef.current
    ) {
      return
    }

    if (exceedsBudget) {
      lastHandledNavIdRef.current = citationNavigation.navigationId
      const reason = `文件体积超出页面行视图上限（${maxPreviewLabel}），请查看历史摘录或下载原件。`
      setHighlightRange(null)
      setCitationNotice({
        reason,
        filename: citationNavigation.filename,
        locatorLabel: formatLocatorLabel(citationNavigation.locator),
        excerpt: citationNavigation.excerpt,
      })
      onCitationUnavailableRef.current?.({
        sourceId: citationNavigation.sourceId,
        sourceVersion: citationNavigation.sourceVersion,
        locator: citationNavigation.locator,
        reason,
      })
      return
    }

    if (error) {
      lastHandledNavIdRef.current = citationNavigation.navigationId
      const reason = "无法读取原件内容，以下为保留的历史摘录。"
      setHighlightRange(null)
      setCitationNotice({
        reason,
        filename: citationNavigation.filename,
        locatorLabel: formatLocatorLabel(citationNavigation.locator),
        excerpt: citationNavigation.excerpt,
      })
      onCitationUnavailableRef.current?.({
        sourceId: citationNavigation.sourceId,
        sourceVersion: citationNavigation.sourceVersion,
        locator: citationNavigation.locator,
        reason,
      })
      return
    }

    if (loading || content === null) {
      return
    }

    lastHandledNavIdRef.current = citationNavigation.navigationId
    const check = validateTextCitationTarget({
      sourceVersion,
      targetVersion: citationNavigation.sourceVersion,
      locator: citationNavigation.locator,
      totalLines: physicalLines.length,
    })

    if (check.ok) {
      setCitationNotice(null)
      setViewMode(kind === "markdown" ? "rendered" : "lines")
      setHighlightRange({
        start: check.lineStart,
        end: check.lineEnd,
        matchTerms: citationNavigation.matchTerms,
      })
      pendingScrollLineRef.current = check.lineStart
      setScrollSeq((n) => n + 1)
    } else {
      setHighlightRange(null)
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
    content,
    error,
    exceedsBudget,
    kind,
    loading,
    maxPreviewLabel,
    physicalLines.length,
    sourceId,
    sourceVersion,
  ])

  useEffect(() => {
    if (viewMode !== "lines" || pendingScrollLineRef.current === null) return
    const targetLine = pendingScrollLineRef.current
    const el = lineRefs.current.get(targetLine)
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "center", behavior: "auto" })
      pendingScrollLineRef.current = null
    }
  }, [viewMode, scrollSeq, physicalLines])

  const isDirty = content !== null && draftContent !== content

  useRecovery(draftKey, isDirty, {version:sourceVersion,size,text:draftContent}, content !== null)
  useEffect(() => {
    const controller = new AbortController()
    const stop = onResume(() => {
      if (!savingEdit) void listSources(notebookId, controller.signal).then(items => {
        if (!controller.signal.aborted) setCachedSources(notebookId,items)
      }).catch(()=>{})
    })
    return () => { stop(); controller.abort() }
  }, [notebookId,savingEdit])
  const dirtyCallback = useRef(onDirtyChange)
  dirtyCallback.current = onDirtyChange
  useEffect(() => {
    if (!isDirty) return
    dirtyCallback.current?.(true)
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener("beforeunload", warn)
    return () => {
      window.removeEventListener("beforeunload", warn)
      dirtyCallback.current?.(false)
    }
  }, [isDirty])

  const handleSaveEdit = useCallback(async (version = sourceVersion) => {
    if (savingEdit || !isDirty) return
    setSavingEdit(true)
    setSaveError(null)
    setSaveNotice(null)
    try {
      const updated = await updateSourceContent(notebookId, sourceId, draftContent, version)
      setConflict(null)
      if (updated.note_id) dispatchNotesUpdated(notebookId)
      setEditBase(null)
      setContent(draftContent)
      const cached = getCachedSources(notebookId)
      if (cached) {
        setCachedSources(
          notebookId,
          cached.map((s) => (s.id === updated.id ? { ...s, ...updated } : s)),
        )
      }
      setSaveNotice("已保存至课程副本并触发重新索引（不影响你的本地原文件）。")
      setViewMode("rendered")
    } catch (err) {
      setSaveError(describeError(err, "保存文档失败。"))
      if (err instanceof WorkspaceRequestError && err.status === 409) {
        try {
          const items = await listSources(notebookId)
          setConflict(items.find(item=>item.id===sourceId) ?? null)
          setCachedSources(notebookId,items)
        } catch { setSaveError("新版本读取失败，请重新保存以检查版本。") }
      }
    } finally {
      setSavingEdit(false)
    }
  }, [draftContent, isDirty, notebookId, savingEdit, sourceId, sourceVersion])

  const renderedViewLabel = kind === "markdown" ? "排版" : "原文"
  const citationLabel =
    viewMode !== "edit" && highlightRange
      ? highlightRange.start === highlightRange.end
        ? `定位第 ${highlightRange.start} 行`
        : `定位第 ${highlightRange.start}–${highlightRange.end} 行`
      : null

  return (
    <div className="sn-reader-doc-view">
      <div
        className={`sn-reader-toolbar${citationLabel ? " has-citation" : ""}`}
        role="toolbar"
        aria-label="文档工具栏"
      >
        <div className="sn-reader-file-meta">
          <SourceKindIcon kind={kind} size={16} />
          <h2 className="sn-reader-filename" title={filename}>
            {filename}
          </h2>
          <span className="sn-reader-size sn-mono">{formatFileSize(size)}</span>
          {isDirty && (
            <span className="sn-reader-citation-pill" style={{ background: "rgba(234, 88, 12, 0.14)", color: "#c2410c" }}>
              未保存修改
            </span>
          )}
          {citationLabel && (
            <span
              className="sn-reader-citation-pill"
              data-testid="reader-citation-located"
            >
              {citationLabel}
            </span>
          )}
        </div>
        <div className="sn-reader-toolbar-group">
          {!exceedsBudget && content !== null && (
            <div
              className="sn-reader-view-switch"
              role="group"
              aria-label="文本阅读视图"
            >
              <button
                type="button"
                className={`sn-reader-btn${viewMode === "rendered" ? " is-active" : ""}`}
                aria-pressed={viewMode === "rendered"}
                onClick={() => setViewMode("rendered")}
              >
                {renderedViewLabel}
              </button>
              <button
                type="button"
                className={`sn-reader-btn${viewMode === "lines" ? " is-active" : ""}`}
                aria-pressed={viewMode === "lines"}
                onClick={() => setViewMode("lines")}
              >
                原文行
              </button>
              {editable && <button
                type="button"
                className={`sn-reader-btn${viewMode === "edit" ? " is-active" : ""}`}
                aria-pressed={viewMode === "edit"}
                data-testid="source-edit-toggle-btn"
                onClick={() => {
                  setSaveError(null)
                  setSaveNotice(null)
                  setViewMode("edit")
                }}
              >
                编辑
              </button>}
            </div>
          )}
          {viewMode === "edit" && (
            <>
              <button
                type="button"
                className="sn-reader-btn is-active"
                disabled={savingEdit || !isDirty}
                data-testid="source-edit-save-btn"
                onClick={() => void handleSaveEdit()}
              >
                {savingEdit ? "保存中…" : "保存副本"}
              </button>
              {isDirty && (
                <button
                  type="button"
                  className="sn-reader-btn"
                  disabled={savingEdit}
                  onClick={() => {
                    setEditBase(null)
                    setDraftContent(content ?? "")
                    setSaveError(null)
                  }}
                >
                  放弃
                </button>
              )}
            </>
          )}
          {obsidianLink && (
            <WorkspaceLink
              className="sn-obs-open-btn"
              href={obsidianLink.obsidian_uri}
              title={`在 Obsidian 中打开原稿：${obsidianLink.vault_name}/${obsidianLink.rel_path}`}
              data-testid="reader-open-in-obsidian-btn"
            >
              <ExternalLink size={12.5} />
              <span>在 Obsidian 中打开</span>
            </WorkspaceLink>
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
      </div>

      {saveError && (
        <div className="sn-reader-edit-banner is-error" role="alert">
          <span>{saveError}</span>
          <button
            type="button"
            className="sn-reader-btn"
            aria-label="关闭错误提示"
            onClick={() => setSaveError(null)}
          >
            <IconClose size={14} />
          </button>
        </div>
      )}
      {saveNotice && (
        <div className="sn-reader-edit-banner" role="status">
          <span>{saveNotice}</span>
          <button
            type="button"
            className="sn-reader-btn"
            onClick={() => setSaveNotice(null)}
          >
            知道了
          </button>
        </div>
      )}

      {citationNotice && (
        <CitationUnavailableBanner
          filename={citationNotice.filename}
          locatorLabel={citationNotice.locatorLabel}
          reason={citationNotice.reason}
          excerpt={citationNotice.excerpt}
          onDismiss={() => setCitationNotice(null)}
        />
      )}

      {exceedsBudget ? (
        <div className="sn-reader-state" role="status">
          <p>
            文件较大（{formatFileSize(size)}），超出页面预览上限（
            {maxPreviewLabel}），请下载原件查看。
          </p>
          <div className="sn-reader-actions">
            <WorkspaceLink
              className="sn-reader-btn sn-reader-link-btn"
              href={downloadUrl}
              download={filename}
            >
              下载原件
            </WorkspaceLink>
          </div>
        </div>
      ) : loading ? (
        <div className="sn-reader-state" role="status">
          正在读取文件内容…
        </div>
      ) : error ? (
        <div className="sn-reader-state sn-reader-error" role="alert">
          <p>{error}</p>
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
      ) : viewMode === "edit" && content !== null ? (
        <div className="sn-reader-edit-pane">
          {conflict && isDirty && <div className="sn-conflict">
            <span>其他设备已修改资料（v{conflict.version}）。</span>
            <button disabled={savingEdit} onClick={()=>{setEditBase(null);setConflict(null);setSaveError(null);setAttempt(n=>n+1)}}>刷新取最新</button>
            <button disabled={savingEdit} onClick={async ()=>{
              setSavingEdit(true)
              try {
                await uploadSource(notebookId,new File([draftContent], "副本-"+filename))
                const items = await listSources(notebookId)
                setCachedSources(notebookId,items)
                setEditBase(null);setConflict(null);setSaveError(null);setAttempt(n=>n+1)
                setSaveNotice("已另存为新资料。")
              } catch(err) { setSaveError(describeError(err,"另存失败，草稿仍保留。")) }
              finally { setSavingEdit(false) }
            }}>另存副本</button>
            <button disabled={savingEdit} onClick={()=>{if(window.confirm("用当前草稿覆盖所示版本？")) void handleSaveEdit(conflict.version)}}>覆盖最新版本</button>
          </div>}
          <div className="sn-reader-edit-hint">
            直接编辑当前课程内的副本（支持 Ctrl+S 快捷保存并重建检索索引，不会改动电脑本地原文件）。
          </div>
          <Suspense fallback={<div className="sn-reader-state">正在加载 Markdown 编辑器…</div>}>
            <LazyMarkdownEditor
              value={draftContent}
              onChange={(next) => {
                setEditBase(next === content ? null : editBase ?? { version: sourceVersion, size })
                setDraftContent(next)
              }}
              onSaveShortcut={() => void handleSaveEdit()}
              disabled={savingEdit}
              previewEnabled={kind === "markdown"}
            />
          </Suspense>
        </div>
      ) : content === null || content.length === 0 ? (
        <div className="sn-reader-state">
          <p>文件内容为空。</p>
        </div>
      ) : viewMode === "lines" ? (
        <div ref={documentPinch} className="sn-reader-doc-scroll sn-reader-lines-scroll">
          <ol className="sn-reader-lines" aria-label="原文行视图">
            {physicalLines.map((lineText, idx) => {
              const lineNumber = idx + 1
              const isHighlighted =
                highlightRange !== null &&
                lineNumber >= highlightRange.start &&
                lineNumber <= highlightRange.end
              return (
                <li
                  key={lineNumber}
                  ref={(el) => {
                    if (el) {
                      lineRefs.current.set(lineNumber, el)
                    } else {
                      lineRefs.current.delete(lineNumber)
                    }
                  }}
                  className={`sn-reader-line-row${
                    isHighlighted ? " is-highlighted" : ""
                  }`}
                  data-line-number={lineNumber}
                  data-highlighted={isHighlighted ? "true" : undefined}
                >
                  <span className="sn-reader-line-num sn-mono" aria-hidden="true">
                    {lineNumber}
                  </span>
                  <span className="sn-reader-line-text">
                    {lineText.length > 0
                      ? highlightEvidenceText(lineText, isHighlighted ? highlightRange.matchTerms : undefined)
                      : "\u00a0"}
                  </span>
                </li>
              )
            })}
          </ol>
        </div>
      ) : kind === "markdown" ? (
        <div ref={documentPinch} className="sn-reader-doc-scroll is-markdown">
          <MarkdownViewer
            content={content}
            citation={highlightRange ?? undefined}
            navigation={scrollSeq}
            allowLocalNoteImages
          />
        </div>
      ) : (
        <div ref={documentPinch} className="sn-reader-doc-scroll">
          <pre className="sn-reader-plain-text">{content}</pre>
        </div>
      )}
    </div>
  )
}

interface ImageEvidenceContext {
  title: string
  subtitle: string | null
  note: string | null
  excerpt: string
}

function ImageContentViewer({
  src,
  filename,
  downloadUrl,
  kind,
  citationPill,
  evidenceContext,
  extraToolbarControls,
  imageAlt,
  imageTestId,
  onImageError,
  errorFallback,
}: {
  src: string
  filename: string
  downloadUrl: string
  kind: SourceKind
  citationPill?: string | null
  evidenceContext?: ImageEvidenceContext | null
  extraToolbarControls?: ReactNode
  imageAlt?: string
  imageTestId?: string
  onImageError?: () => void
  errorFallback?: ReactNode
}) {
  const imgRef = useRef<HTMLImageElement | null>(null)
  const toolbarRef = useRef<HTMLDivElement | null>(null)
  const menuWrapRef = useRef<HTMLDivElement | null>(null)
  const onImageErrorRef = useRef(onImageError)
  onImageErrorRef.current = onImageError

  const [loaded, setLoaded] = useState(false)
  const [error, setError] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [contextOpen, setContextOpen] = useState(true)
  const [zoomMode, setZoomMode] = useState<number | "fit">("fit")
  const [naturalSize, setNaturalSize] = useState<{
    width: number
    height: number
  } | null>(null)
  const [toolbarWidth, setToolbarWidth] = useState<number>(720)
  const [moreOpen, setMoreOpen] = useState(false)
  const uiScale = useWorkspaceScale()

  const zoomModeRef = useRef(zoomMode)
  zoomModeRef.current = zoomMode
  const zoomStatus: TabNativeZoomStatus = error
    ? "unavailable"
    : !loaded
      ? "loading"
      : "ready"
  const zoomStatusRef = useRef<TabNativeZoomStatus>(zoomStatus)
  zoomStatusRef.current = zoomStatus

  useEffect(() => {
    setLoaded(false)
    setError(false)
    setZoomMode("fit")
    setNaturalSize(null)
    setContextOpen(true)
  }, [src, attempt])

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
      if (event.key === "Escape") {
        setMoreOpen(false)
      }
    }
    document.addEventListener("mousedown", handleOutside)
    document.addEventListener("keydown", handleEsc)
    return () => {
      document.removeEventListener("mousedown", handleOutside)
      document.removeEventListener("keydown", handleEsc)
    }
  }, [moreOpen])

  const resolveFitScale = useCallback(() => {
    const img = imgRef.current
    if (img && img.naturalWidth > 0 && img.clientWidth > 0) {
      return img.clientWidth / img.naturalWidth
    }
    return 1
  }, [])

  const getCurrentScale = useCallback(() => {
    if (typeof zoomModeRef.current === "number") return zoomModeRef.current
    return resolveFitScale()
  }, [resolveFitScale])

  const imageStage=useCallback((stage:HTMLDivElement|null)=>{
    if(!stage)return
    let u=0,v=0
    return attachDocumentPinch(stage,{
      begin(x,y){
        const r=imgRef.current!.getBoundingClientRect()
        u=(x-r.left)/r.width
        v=(y-r.top)/r.height
        const scale=getCurrentScale()
        return {scale,min:Math.min(scale,IMAGE_ZOOM_MIN),max:IMAGE_ZOOM_MAX}
      },
      commit(next,x,y){
        flushSync(()=>setZoomMode(next))
        const r=imgRef.current!.getBoundingClientRect()
        stage.scrollBy(r.left+u*r.width-x,r.top+v*r.height-y)
      }
    })
  },[getCurrentScale])
  const zoomIn = useCallback(() => {
    setZoomMode((currentMode) => {
      const base =
        typeof currentMode === "number" ? currentMode : resolveFitScale()
      const next = IMAGE_ZOOM_LEVELS.find((level) => level > base + 0.02)
      return next ?? IMAGE_ZOOM_MAX
    })
  }, [resolveFitScale])

  const zoomOut = useCallback(() => {
    setZoomMode((currentMode) => {
      const base =
        typeof currentMode === "number" ? currentMode : resolveFitScale()
      for (let i = IMAGE_ZOOM_LEVELS.length - 1; i >= 0; i -= 1) {
        if (IMAGE_ZOOM_LEVELS[i] < base - 0.02) {
          return IMAGE_ZOOM_LEVELS[i]
        }
      }
      return IMAGE_ZOOM_MIN
    })
  }, [resolveFitScale])

  const nativeZoomController = useMemo(
    () => ({
      kind: "image" as const,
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
        setZoomMode("fit")
      },
      getScale: () => getCurrentScale(),
      setScale: (targetScale: number) => {
        if (zoomStatusRef.current !== "ready") return
        setZoomMode(snapScaleToLevels(targetScale, IMAGE_ZOOM_LEVELS))
      },
      getStatus: () => zoomStatusRef.current,
      getReportedZoom: () =>
        zoomModeRef.current === "fit" ? "fit" : String(zoomModeRef.current),
    }),
    [getCurrentScale, zoomIn, zoomOut],
  )

  useRegisterTabNativeZoom(
    nativeZoomController,
    zoomMode === "fit" ? "fit" : String(zoomMode),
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
    if (event.key === "+" || event.key === "=") {
      event.preventDefault()
      zoomIn()
    } else if (event.key === "-") {
      event.preventDefault()
      zoomOut()
    } else if (event.key === "0") {
      event.preventDefault()
      setZoomMode("fit")
    }
  }

  // Priority-based overflow: keep filename + 适应窗口 on narrowest widths,
  // move 100%/下载原件 first, then zoom +/- into "更多" menu when very narrow.
  // Scale threshold inversely with uiScale so scaled controls collapse before overflowing.
  const effectiveToolbarWidth = toolbarWidth / uiScale
  const isCompactTier = effectiveToolbarWidth < 580
  const isNarrowTier = effectiveToolbarWidth < 460
  const zoomPercent =
    typeof zoomMode === "number" ? `${Math.round(zoomMode * 100)}%` : null

  const zoomedStyle =
    typeof zoomMode === "number" && naturalSize
      ? {
          width: `${Math.max(1, Math.round(naturalSize.width * zoomMode))}px`,
          height: `${Math.max(1, Math.round(naturalSize.height * zoomMode))}px`,
        }
      : undefined

  return (
    <div className="sn-reader-image-view" onKeyDown={handleKeyDown}>
      <div
        ref={toolbarRef}
        className={`sn-reader-toolbar${citationPill ? " has-citation" : ""}`}
        role="toolbar"
        aria-label="图片预览工具栏"
      >
        <div className="sn-reader-file-meta">
          <SourceKindIcon kind={kind} size={16} />
          <h2 className="sn-reader-filename" title={filename}>
            {filename}
          </h2>
          {citationPill && (
            <span
              className="sn-reader-citation-pill"
              data-testid="reader-citation-located"
            >
              {citationPill}
            </span>
          )}
          {zoomPercent && (
            <span className="sn-reader-zoom-readout sn-mono" aria-live="polite">
              {zoomPercent}
            </span>
          )}
        </div>

        <div className="sn-reader-toolbar-group">
          {extraToolbarControls}
          {!isNarrowTier && (
            <>
              <button
                type="button"
                className="sn-reader-btn sn-reader-btn-icon"
                disabled={typeof zoomMode === "number" && zoomMode <= IMAGE_ZOOM_MIN}
                onClick={zoomOut}
                aria-label="缩小图片"
                title="缩小 (-)"
              >
                <IconZoomOut size={14} />
                <span className="sn-reader-btn-label">缩小</span>
              </button>
              <button
                type="button"
                className="sn-reader-btn sn-reader-btn-icon"
                disabled={typeof zoomMode === "number" && zoomMode >= IMAGE_ZOOM_MAX}
                onClick={zoomIn}
                aria-label="放大图片"
                title="放大 (+)"
              >
                <IconZoomIn size={14} />
                <span className="sn-reader-btn-label">放大</span>
              </button>
            </>
          )}

          <button
            type="button"
            className={`sn-reader-btn${zoomMode === "fit" ? " is-active" : ""}`}
            aria-pressed={zoomMode === "fit"}
            onClick={() => setZoomMode("fit")}
            title="适应窗口 (0)"
          >
            <IconFitWindow size={14} />
            <span>适应窗口</span>
          </button>

          {!isCompactTier && (
            <>
              <button
                type="button"
                className={`sn-reader-btn${zoomMode === 1 ? " is-active" : ""}`}
                aria-pressed={zoomMode === 1}
                aria-label="原始大小 100%"
                onClick={() => setZoomMode(1)}
              >
                100%
              </button>
              <WorkspaceLink
                className="sn-reader-btn sn-reader-link-btn"
                href={downloadUrl}
                download={filename}
              >
                <IconDownload size={14} />
                <span>下载原件</span>
              </WorkspaceLink>
            </>
          )}

          {isCompactTier && (
            <div className="sn-reader-more-wrap" ref={menuWrapRef}>
              <button
                type="button"
                className="sn-reader-btn sn-reader-more-btn"
                aria-haspopup="menu"
                aria-expanded={moreOpen}
                aria-label="更多操作"
                onClick={() => setMoreOpen((open) => !open)}
              >
                <IconMore size={15} />
                <span>更多</span>
              </button>
              {moreOpen && (
                <div className="sn-reader-more-menu" role="menu" aria-label="图片更多操作">
                  {isNarrowTier && (
                    <>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-reader-menu-item"
                        disabled={
                          typeof zoomMode === "number" &&
                          zoomMode >= IMAGE_ZOOM_MAX
                        }
                        onClick={() => {
                          zoomIn()
                          setMoreOpen(false)
                        }}
                      >
                        <IconZoomIn size={14} />
                        <span>放大图片</span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        className="sn-reader-menu-item"
                        disabled={
                          typeof zoomMode === "number" &&
                          zoomMode <= IMAGE_ZOOM_MIN
                        }
                        onClick={() => {
                          zoomOut()
                          setMoreOpen(false)
                        }}
                      >
                        <IconZoomOut size={14} />
                        <span>缩小图片</span>
                      </button>
                    </>
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    className={`sn-reader-menu-item${zoomMode === 1 ? " is-active" : ""}`}
                    onClick={() => {
                      setZoomMode(1)
                      setMoreOpen(false)
                    }}
                  >
                    <span>原始大小 100%</span>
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

      {evidenceContext && contextOpen && !error && (
        <div
          className="sn-reader-evidence-context"
          role="region"
          aria-label="内嵌图片证据上下文"
          data-testid="reader-evidence-context"
        >
          <div className="sn-reader-evidence-context-head">
            <div className="sn-reader-evidence-context-title">
              <strong>{evidenceContext.title}</strong>
              {evidenceContext.subtitle && (
                <span className="sn-reader-evidence-context-label">
                  {evidenceContext.subtitle}
                </span>
              )}
            </div>
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setContextOpen(false)}
            >
              收起
            </button>
          </div>
          {evidenceContext.note && (
            <p className="sn-reader-evidence-context-note">
              {evidenceContext.note}
            </p>
          )}
          <SafePlainMathContent
            as="blockquote"
            content={evidenceContext.excerpt}
            className="sn-reader-citation-excerpt"
          />
        </div>
      )}

      {error ? (
        errorFallback ? (
          <div className="sn-reader-evidence-fallback">
            {errorFallback}
            <div className="sn-reader-state">
              <div className="sn-reader-actions">
                <button
                  type="button"
                  className="sn-reader-btn"
                  onClick={() => setAttempt((n) => n + 1)}
                >
                  重试加载原图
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
          </div>
        ) : (
          <div className="sn-reader-state sn-reader-error" role="alert">
            <p>无法显示此图片，请重试或下载原件查看。</p>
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
        )
      ) : (
        <div
          ref={loaded?imageStage:undefined}
          onDoubleClick={e=>{
            if(!e.currentTarget.closest("[data-fusion=desktop]"))setZoomMode("fit")
          }}
          className="sn-reader-image-stage"
          tabIndex={0}
          role="region"
          aria-label={`${imageAlt ?? filename} 图片预览，可用加减号缩放`}
        >
          {!loaded && (
            <div className="sn-reader-inline-status" role="status">
              正在加载图片…
            </div>
          )}
          <WorkspaceImage
            ref={imgRef}
            key={`${src}-${attempt}`}
            src={src}
            alt={imageAlt ?? filename}
            data-testid={imageTestId}
            style={zoomedStyle}
            className={`sn-reader-image${loaded ? " is-loaded" : ""}${zoomMode === "fit" ? " is-fit" : " is-zoomed"}`}
            onLoad={(e) => {
              const img = e.currentTarget
              if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                setNaturalSize({
                  width: img.naturalWidth,
                  height: img.naturalHeight,
                })
              }
              setLoaded(true)
            }}
            onError={() => {
              setError(true)
              onImageErrorRef.current?.()
            }}
          />
        </div>
      )}
    </div>
  )
}

function ForgeInteractiveHtmlSourceViewer({
  notebookId,
  assetId,
  revision,
  title,
  fallbackNode,
}: {
  notebookId: string
  assetId: string
  revision?: number
  title: string
  fallbackNode: ReactNode
}) {
  const [mode, setMode] = useState<"sandbox" | "text">("sandbox")
  const [previewHtml, setPreviewHtml] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [reloadKey, setReloadKey] = useState(1)

  useEffect(() => {
    let active = true
    setFailed(false)
    setPreviewHtml(null)
    void getInteractiveHtmlArtifact(notebookId, assetId, { revision: revision ?? null })
      .then((art) => {
        if (!active) return
        setPreviewHtml(art.preview_html || "")
      })
      .catch(() => {
        if (!active) return
        setFailed(true)
      })
    return () => {
      active = false
    }
  }, [notebookId, assetId, revision])

  if (failed) {
    return (
      <>
        <div className="sn-html-source-sandbox-bar">
          <span>原交互网页（v{revision ?? 1}）已删除或不可用，当前展示发布时保存的索引摘录。</span>
        </div>
        {fallbackNode}
      </>
    )
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0 }}>
      <div className="sn-html-source-sandbox-bar">
        <span>
          来自 Forge 交互式网页 · 锁定版本 <strong>v{revision ?? 1}</strong>（后续迭代不影响此引用）
        </span>
        <div style={{ display: "inline-flex", gap: 6 }}>
          <button
            type="button"
            className={`sn-btn sn-btn-sm ${mode === "sandbox" ? "sn-btn-primary" : "sn-btn-ghost"}`}
            onClick={() => setMode("sandbox")}
          >
            沙箱预览
          </button>
          <button
            type="button"
            className={`sn-btn sn-btn-sm ${mode === "text" ? "sn-btn-primary" : "sn-btn-ghost"}`}
            onClick={() => setMode("text")}
          >
            索引正文
          </button>
          {mode === "sandbox" && (
            <button
              type="button"
              className="sn-btn sn-btn-ghost sn-btn-sm"
              onClick={() => setReloadKey((k) => k + 1)}
            >
              重跑
            </button>
          )}
        </div>
      </div>
      {mode === "sandbox" && previewHtml ? (
        <HtmlSandboxFrame
          srcUrl={getInteractiveHtmlPreviewUrl(notebookId, assetId, {
            revision: revision ?? null,
            reloadKey,
          })}
          title={title}
          reloadKey={reloadKey}
        />
      ) : mode === "sandbox" ? (
        <div className="sn-reader-status" role="status">正在加载 v{revision ?? 1} 离线沙箱…</div>
      ) : (
        fallbackNode
      )}
    </div>
  )
}

export function SourceReader({
  notebookId,
  sourceId,
  citationNavigation,
  onCitationUnavailable,
  onDirtyChange,
}: SourceReaderProps) {
  const [source, setSource] = useState<SourceItem | null>(
    () => findCachedSource(notebookId, sourceId) ?? null,
  )
  const [resolving, setResolving] = useState(
    () => Boolean(notebookId && sourceId && !findCachedSource(notebookId, sourceId)),
  )
  const [resolveError, setResolveError] = useState<string | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [officeCitationView, setOfficeCitationView] = useState<
    "evidence" | "preview"
  >("evidence")
  const [previewNonce, setPreviewNonce] = useState(0)
  const [officeActionBusy, setOfficeActionBusy] = useState(false)
  const [officeNotice, setOfficeNotice] = useState<string | null>(null)
  const isCanvasSource = Boolean(
    source &&
      (source.kind === "pdf" ||
        source.kind === "presentation" ||
        (source.kind === "document" &&
          !source.filename.toLowerCase().endsWith(".epub"))),
  )
  const isOfficeCanvasSource = Boolean(
    source &&
      isCanvasSource &&
      (source.kind === "document" || source.kind === "presentation"),
  )
  const pdfAnnotations = usePdfAnnotations(
    source?.notebook_id,
    source?.id,
    source?.version,
    isCanvasSource,
  )

  useEffect(() => {
    setOfficeNotice(null)
    setPreviewNonce(0)
  }, [source?.id, source?.version])

  const desktopBridge = typeof window !== "undefined"
    ? desktopControls(window, gateway, remote, account()?.profile)
    : null
  const canUseLocalOffice = !remote || Boolean(desktopBridge)

  const handleOpenOfficeLocally = useCallback(async () => {
    if (!source || officeActionBusy) return
    setOfficeActionBusy(true)
    setOfficeNotice(null)
    try {
      if (remote) {
        const controls = desktopControls(window, gateway, remote, account()?.profile)
        if (!controls) {
          setOfficeNotice("仅电脑本机桌面端支持直接调用本机 Office 打开。")
          return
        }
        await requestDesktopSourceLocal(controls, "openSourceLocal", source.notebook_id, source.id)
      } else {
        await openSourceLocally(source.notebook_id, source.id)
      }
      setOfficeNotice(
        "已调用本机 Office/默认程序打开副本；保存后点击「刷新同步」即可更新预览与索引。",
      )
    } catch (err: unknown) {
      setOfficeNotice(describeError(err, "调用本机程序失败。"))
    } finally {
      setOfficeActionBusy(false)
    }
  }, [officeActionBusy, source])

  const handleSyncOfficeLocal = useCallback(async () => {
    if (!source || officeActionBusy) return
    setOfficeActionBusy(true)
    setOfficeNotice(null)
    try {
      let res: { changed?: boolean; version?: number; size?: number; sha256?: string }
      if (remote) {
        const controls = desktopControls(window, gateway, remote, account()?.profile)
        if (!controls) {
          setOfficeNotice("仅电脑本机桌面端支持同步本机 Office 编辑。")
          return
        }
        res = await requestDesktopSourceLocal(controls, "syncSourceLocal", source.notebook_id, source.id)
      } else {
        res = await syncSourceLocalEdits(source.notebook_id, source.id)
      }
      if (res.changed && typeof res.version === "number" && typeof res.size === "number" && typeof res.sha256 === "string") {
        const cached = getCachedSources(source.notebook_id)
        if (cached) {
          setCachedSources(
            source.notebook_id,
            cached.map((s) =>
              s.id === source.id
                ? { ...s, version: res.version!, size: res.size!, sha256: res.sha256! }
                : s,
            ),
          )
        }
        setOfficeNotice(
          `已检测到本机保存的新修改（v${res.version}），正在刷新高保真预览并重新建立索引。`,
        )
      } else {
        setOfficeNotice("已触发重新生成高保真预览。")
      }
      setPreviewNonce((n) => n + 1)
    } catch (err: unknown) {
      setOfficeNotice(describeError(err, "刷新同步失败。"))
    } finally {
      setOfficeActionBusy(false)
    }
  }, [officeActionBusy, source])
  const activeTargetRef = useRef({ notebookId, sourceId })
  activeTargetRef.current = { notebookId, sourceId }
  const reportedMissingNavRef = useRef<number | null>(null)
  const reportedAssetErrorNavRef = useRef<number | null>(null)
  const onCitationUnavailableRef = useRef(onCitationUnavailable)
  onCitationUnavailableRef.current = onCitationUnavailable

  const matchingCitation =
    citationNavigation && citationNavigation.sourceId === sourceId
      ? citationNavigation
      : null
  const parsedCitation = matchingCitation?.locator.kind === "parsed" ? matchingCitation : null

  const hasEmbeddedAssetCitation = Boolean(
    source &&
      matchingCitation &&
      ((source.kind === "presentation" &&
        matchingCitation.locator.kind === "slide" &&
        matchingCitation.locator.object_kind === "image" &&
        Boolean(matchingCitation.locator.asset_id)) ||
        (source.kind === "document" &&
          matchingCitation.locator.kind === "docx" &&
          matchingCitation.locator.object_kind === "image" &&
          Boolean(matchingCitation.locator.asset_id))),
  )

  useEffect(() => {
    if (matchingCitation && hasEmbeddedAssetCitation) {
      setOfficeCitationView("evidence")
    }
  }, [matchingCitation?.navigationId, hasEmbeddedAssetCitation])

  const hasNativeReaderKind = Boolean(
    !resolving &&
      !resolveError &&
      source &&
      source.notebook_id === notebookId &&
      source.id === sourceId &&
      (source.kind === "pdf" ||
        (source.kind === "document" &&
          !source.filename.toLowerCase().endsWith(".epub")) ||
        source.kind === "presentation" ||
        source.kind === "image"),
  )
  useClaimTabNativeZoom(hasNativeReaderKind)

  useEffect(() => {
    if (!notebookId || !sourceId) return
    return subscribeSourcesCache(notebookId, () => {
      const hit = findCachedSource(notebookId, sourceId)
      if (hit) {
        setSource(hit)
        setResolving(false)
        setResolveError(null)
      } else if (getCachedSources(notebookId) !== undefined) {
        setSource(null)
        setResolving(false)
        setResolveError("未找到该资料，可能不属于当前课程或已被移除。")
      }
    })
  }, [notebookId, sourceId])

  useEffect(() => {
    setResolveError(null)
    if (!notebookId || !sourceId) {
      setSource(null)
      setResolving(false)
      return
    }

    const cached = findCachedSource(notebookId, sourceId)
    if (cached && cached.notebook_id === notebookId && cached.id === sourceId) {
      setSource(cached)
      setResolving(false)
      return
    }

    setSource(null)
    setResolving(true)
    const controller = new AbortController()
    const snapshotVersion = beginSourcesListFetch()

    void listSources(notebookId, controller.signal)
      .then((list) => {
        if (
          controller.signal.aborted ||
          activeTargetRef.current.notebookId !== notebookId ||
          activeTargetRef.current.sourceId !== sourceId
        ) {
          return
        }
        const stored = setCachedSources(notebookId, list, { snapshotVersion })
        const match =
          stored.find(
            (item) => item.id === sourceId && item.notebook_id === notebookId,
          ) ?? null
        setSource(match)
        setResolving(false)
        if (!match) {
          setResolveError("未找到该资料，可能不属于当前课程或已被移除。")
        }
      })
      .catch((err: unknown) => {
        if (
          controller.signal.aborted ||
          activeTargetRef.current.notebookId !== notebookId ||
          activeTargetRef.current.sourceId !== sourceId
        ) {
          return
        }
        const cached = findCachedSource(notebookId, sourceId)
        setSource(cached ?? null)
        setResolving(false)
        setResolveError(cached ? null : describeError(err, "读取资料信息失败。"))
      })

    return () => controller.abort()
  }, [notebookId, sourceId, attempt])

  const isSourceMissing =
    !resolving &&
    Boolean(notebookId && sourceId) &&
    (Boolean(resolveError) ||
      !source ||
      source.notebook_id !== notebookId ||
      source.id !== sourceId)

  const unsupportedCitationKind =
    !isSourceMissing &&
    !resolving &&
    source &&
    matchingCitation &&
    source.kind !== "pdf" &&
    source.kind !== "markdown" &&
    source.kind !== "text" &&
    source.kind !== "document" &&
    source.kind !== "presentation" &&
    !(source.kind === "spreadsheet" && matchingCitation.locator.kind === "spreadsheet") &&
    !(source.kind === "image" && matchingCitation.locator.kind === "image")

  const citationIssue = unsupportedCitationKind
    ? "当前资料类型不支持引用定位，以下为保留的历史摘录。"
    : source && matchingCitation &&
        (source.kind === "spreadsheet" || source.kind === "image") &&
        source.version !== matchingCitation.sourceVersion
      ? "资料版本已变更，以下为保留的历史摘录。"
      : null

  const embeddedAssetValidation = useMemo(() => {
    if (!source || !matchingCitation || !hasEmbeddedAssetCitation) {
      return null
    }
    return validateAssetCitationTarget({
      sourceKind: source.kind,
      sourceVersion: source.version,
      targetVersion: matchingCitation.sourceVersion,
      locator: matchingCitation.locator,
    })
  }, [hasEmbeddedAssetCitation, matchingCitation, source])

  useEffect(() => {
    if (!matchingCitation) return
    if (matchingCitation.navigationId === reportedMissingNavRef.current) return
    if (isSourceMissing) {
      reportedMissingNavRef.current = matchingCitation.navigationId
      onCitationUnavailableRef.current?.({
        sourceId: matchingCitation.sourceId,
        sourceVersion: matchingCitation.sourceVersion,
        locator: matchingCitation.locator,
        reason: resolveError ?? "未找到该资料，可能不属于当前课程或已被移除。",
      })
    } else if (citationIssue) {
      reportedMissingNavRef.current = matchingCitation.navigationId
      onCitationUnavailableRef.current?.({
        sourceId: matchingCitation.sourceId,
        sourceVersion: matchingCitation.sourceVersion,
        locator: matchingCitation.locator,
        reason: citationIssue,
      })
    } else if (
      embeddedAssetValidation &&
      !embeddedAssetValidation.ok
    ) {
      reportedMissingNavRef.current = matchingCitation.navigationId
      onCitationUnavailableRef.current?.({
        sourceId: matchingCitation.sourceId,
        sourceVersion: matchingCitation.sourceVersion,
        locator: matchingCitation.locator,
        reason: embeddedAssetValidation.reason,
      })
    }
  }, [
    citationIssue,
    embeddedAssetValidation,
    isSourceMissing,
    matchingCitation,
    resolveError,
  ])

  if (!notebookId || !sourceId) {
    return (
      <section className="sn-source-reader" aria-label="资料阅读器">
        <div className="sn-reader-state">
          <p>请从左侧来源列表选择一份资料开始阅读。</p>
        </div>
      </section>
    )
  }

  if (resolving) {
    return (
      <section className="sn-source-reader" aria-label="资料阅读器">
        {matchingCitation && (
          <CitationUnavailableBanner
            filename={matchingCitation.filename}
            locatorLabel={formatLocatorLabel(matchingCitation.locator)}
            reason="正在核对资料状态，以下为当时保留的摘录。"
            excerpt={matchingCitation.excerpt}
          />
        )}
        <div className="sn-reader-state" role="status">
          正在读取资料信息…
        </div>
      </section>
    )
  }

  if (
    resolveError ||
    !source ||
    source.notebook_id !== notebookId ||
    source.id !== sourceId
  ) {
    if (matchingCitation) {
      return (
        <section
          className="sn-source-reader"
          aria-label={`引用摘录：${matchingCitation.filename}`}
        >
          <CitationUnavailableBanner
            filename={matchingCitation.filename}
            locatorLabel={formatLocatorLabel(matchingCitation.locator)}
            reason={
              resolveError ?? "未找到该资料，可能不属于当前课程或已被移除。"
            }
            excerpt={matchingCitation.excerpt}
          />
          <div className="sn-reader-state">
            <button
              type="button"
              className="sn-reader-btn"
              onClick={() => setAttempt((n) => n + 1)}
            >
              重新查找资料
            </button>
          </div>
        </section>
      )
    }

    return (
      <section className="sn-source-reader" aria-label="资料阅读器">
        <div className="sn-reader-state sn-reader-error" role="alert">
          <p>{resolveError ?? "未找到对应资料。"}</p>
          <button
            type="button"
            className="sn-reader-btn"
            onClick={() => setAttempt((n) => n + 1)}
          >
            重试
          </button>
        </div>
      </section>
    )
  }

  const downloadUrl = sourceFileUrl(notebookId, source.id, true)
  const fileUrl = sourceFileUrl(notebookId, source.id, false)

  return (
    <section className="sn-source-reader" aria-label={`阅读：${source.filename}`}>
      <div
        className="sn-reader-body"
        key={source.kind === "text" || source.kind === "markdown"
          ? `${source.notebook_id}:${source.id}`
          : `${source.notebook_id}:${source.id}:v${source.version}`}
      >
        {parsedCitation && (
          <CitationUnavailableBanner
            filename={parsedCitation.filename}
            locatorLabel={formatLocatorLabel(parsedCitation.locator)}
            reason={source.version !== parsedCitation.sourceVersion
              ? "资料版本已变更，显示历史解析摘录。"
              : "解析位置尚未映射到原件，预览保持原阅读位置。"}
            excerpt={parsedCitation.excerpt}
          />
        )}
        {citationIssue && matchingCitation && !parsedCitation && (
          <CitationUnavailableBanner
            filename={matchingCitation.filename}
            locatorLabel={formatLocatorLabel(matchingCitation.locator)}
            reason={citationIssue}
            excerpt={matchingCitation.excerpt}
          />
        )}

        {(source.kind === "text" || source.kind === "markdown") &&
          source.forge_provenance?.kind === "interactive_html" &&
          source.forge_provenance.asset_id &&
          notebookId ? (
          <ForgeInteractiveHtmlSourceViewer
            notebookId={notebookId}
            assetId={source.forge_provenance.asset_id}
            revision={source.forge_provenance.revision}
            title={source.filename}
            fallbackNode={
              <TextContentViewer
                notebookId={notebookId}
                sourceId={source.id}
                sourceVersion={source.version}
                kind={source.kind}
                size={source.size}
                filename={source.filename}
                downloadUrl={downloadUrl}
                editable={false}
                citationNavigation={matchingCitation}
                onCitationUnavailable={onCitationUnavailable}
              />
            }
          />
        ) : (source.kind === "text" || source.kind === "markdown") && (
          <TextContentViewer
            notebookId={notebookId}
            sourceId={source.id}
            sourceVersion={source.version}
            kind={source.kind}
            size={source.size}
            filename={source.filename}
            downloadUrl={downloadUrl}
            onDirtyChange={onDirtyChange}
            editable={!source.forge_provenance && !source.obsidian_link}
            obsidianLink={source.obsidian_link}
            citationNavigation={matchingCitation}
            onCitationUnavailable={onCitationUnavailable}
          />
        )}

        {source.kind === "image" && (
          <ImageContentViewer
            src={fileUrl}
            filename={source.filename}
            downloadUrl={downloadUrl}
            kind={source.kind}
          />
        )}

        {source.kind === "document" &&
          source.filename.toLowerCase().endsWith(".epub") && (
            <EpubChapterViewer
              notebookId={notebookId}
              sourceId={source.id}
              filename={source.filename}
              size={source.size}
              downloadUrl={downloadUrl}
              citationNavigation={matchingCitation}
            />
          )}

        {(source.kind === "pdf" ||
          (source.kind === "document" &&
            !source.filename.toLowerCase().endsWith(".epub")) ||
          source.kind === "presentation") &&
          (hasEmbeddedAssetCitation &&
          matchingCitation &&
          officeCitationView === "evidence" ? (
            embeddedAssetValidation && embeddedAssetValidation.ok ? (
              <ImageContentViewer
                src={sourceAssetUrl(
                  notebookId,
                  source.id,
                  embeddedAssetValidation.assetId,
                  source.version,
                )}
                filename={source.filename}
                downloadUrl={downloadUrl}
                kind={source.kind}
                citationPill={formatLocatorLabel(matchingCitation.locator)}
                imageAlt={
                  embeddedAssetValidation.label ??
                  `${source.filename} ${formatLocatorLabel(matchingCitation.locator)}`
                }
                imageTestId="reader-evidence-image"
                evidenceContext={{
                  title: formatLocatorLabel(matchingCitation.locator),
                  subtitle: embeddedAssetValidation.label,
                  note:
                    source.kind === "document"
                      ? "已直接定位 Word 原始内嵌图片（未猜测页码）。"
                      : embeddedAssetValidation.slideNumber !== null
                        ? `来自第 ${embeddedAssetValidation.slideNumber} 页幻灯片的原始内嵌图片。`
                        : null,
                  excerpt: matchingCitation.excerpt,
                }}
                extraToolbarControls={
                  <div
                    className="sn-reader-view-switch"
                    role="group"
                    aria-label="证据阅读视图"
                  >
                    <button
                      type="button"
                      className="sn-reader-btn is-active"
                      aria-pressed="true"
                      onClick={() => setOfficeCitationView("evidence")}
                    >
                      原图证据
                    </button>
                    <button
                      type="button"
                      className="sn-reader-btn"
                      aria-pressed="false"
                      onClick={() => setOfficeCitationView("preview")}
                    >
                      {source.kind === "presentation" &&
                      embeddedAssetValidation.slideNumber !== null
                        ? `第 ${embeddedAssetValidation.slideNumber} 页幻灯片`
                        : "文档预览"}
                    </button>
                  </div>
                }
                onImageError={() => {
                  if (
                    reportedAssetErrorNavRef.current !==
                    matchingCitation.navigationId
                  ) {
                    reportedAssetErrorNavRef.current =
                      matchingCitation.navigationId
                    onCitationUnavailableRef.current?.({
                      sourceId: matchingCitation.sourceId,
                      sourceVersion: matchingCitation.sourceVersion,
                      locator: matchingCitation.locator,
                      reason:
                        "无法加载该内嵌原图，可能已被移除或版本已变更，以下为保留的历史摘录。",
                    })
                  }
                }}
                errorFallback={
                  <CitationUnavailableBanner
                    filename={matchingCitation.filename}
                    locatorLabel={formatLocatorLabel(matchingCitation.locator)}
                    reason="无法加载该内嵌原图，可能已被移除或版本已变更，以下为保留的历史摘录。"
                    excerpt={matchingCitation.excerpt}
                  />
                }
              />
            ) : (
              <div className="sn-reader-doc-view">
                <div className="sn-reader-toolbar" role="toolbar" aria-label="文档工具栏">
                  <div className="sn-reader-file-meta">
                    <SourceKindIcon kind={source.kind} size={16} />
                    <h2 className="sn-reader-filename" title={source.filename}>
                      {source.filename}
                    </h2>
                  </div>
                  <div className="sn-reader-toolbar-group">
                    <button
                      type="button"
                      className="sn-reader-btn"
                      onClick={() => setOfficeCitationView("preview")}
                    >
                      查看文档预览
                    </button>
                    <WorkspaceLink
                      className="sn-reader-btn sn-reader-link-btn"
                      href={downloadUrl}
                      download={source.filename}
                    >
                      <IconDownload size={14} />
                      <span>下载原件</span>
                    </WorkspaceLink>
                  </div>
                </div>
                <CitationUnavailableBanner
                  filename={matchingCitation.filename}
                  locatorLabel={formatLocatorLabel(matchingCitation.locator)}
                  reason={
                    embeddedAssetValidation && !embeddedAssetValidation.ok
                      ? embeddedAssetValidation.reason
                      : "无法定位内嵌原图，以下为保留的历史摘录。"
                  }
                  excerpt={matchingCitation.excerpt}
                />
              </div>
            )
          ) : (
            <div style={{ display: "flex", flexDirection: "column", flex: "1 1 auto", minHeight: 0, height: "100%" }}>
              {officeNotice && (
                <div
                  className="sn-reader-office-notice"
                  role="status"
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 8,
                    padding: "6px 12px",
                    fontSize: 12,
                    background: "rgba(37, 99, 235, 0.08)",
                    color: "var(--sn-text, #1f2937)",
                    borderBottom: "1px solid var(--sn-border, #e5e7eb)",
                    flexShrink: 0,
                  }}
                >
                  <span>{officeNotice}</span>
                  <button
                    type="button"
                    className="sn-reader-btn"
                    onClick={() => setOfficeNotice(null)}
                  >
                    收起
                  </button>
                </div>
              )}
              <PdfAnnotationToolbar controller={pdfAnnotations} />
              <div style={{ flex: "1 1 auto", minHeight: 0, display: "flex", flexDirection: "column" }}>
                <Suspense
                  fallback={
                    <div className="sn-reader-state" role="status">
                      正在初始化 PDF 阅读器…
                    </div>
                  }
                >
                  <LazyPdfCanvasViewer
                    url={
                      source.kind === "pdf"
                        ? fileUrl
                        : sourcePreviewStreamUrl(notebookId, source.id, {
                            refresh: previewNonce > 0,
                            nonce: previewNonce > 0 ? previewNonce : undefined,
                          })
                    }
                    filename={source.filename}
                    kind={source.kind}
                    indexStatus={normalizeIndexStatus(
                      source.index_status,
                      source.kind,
                      source.filename,
                    )}
                    downloadUrl={downloadUrl}
                    isOfficePreview={source.kind !== "pdf"}
                    notebookId={source.notebook_id}
                    sourceId={source.id}
                    sourceVersion={source.version}
                    citationNavigation={parsedCitation ? null : matchingCitation}
                    onCitationUnavailable={onCitationUnavailable}
                    renderPageOverlay={(pageNumber) => (
                      <PdfPageAnnotationOverlay
                        pageNumber={pageNumber}
                        controller={pdfAnnotations}
                      />
                    )}
                    extraToolbarControls={
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                        <button
                          type="button"
                          data-testid="pdf-annotation-toggle-btn"
                          className={`sn-reader-btn${pdfAnnotations.toolbarOpen ? " is-active" : ""}`}
                          aria-pressed={pdfAnnotations.toolbarOpen}
                          title="开启非破坏性画笔/荧光笔/便签批注层（不修改原件）"
                          onClick={()=>{
                            window.getSelection()?.removeAllRanges()
                            const next=!pdfAnnotations.toolbarOpen
                            pdfAnnotations.setTool(next?"highlighter":"browse")
                            pdfAnnotations.setToolbarOpen(next)
                          }}
                        >
                          批注画笔
                          {pdfAnnotations.totalCount > 0
                            ? ` (${pdfAnnotations.totalCount})`
                            : ""}
                        </button>
                        {isOfficeCanvasSource && canUseLocalOffice && (
                          <>
                            <button
                              type="button"
                              data-testid="office-open-local-btn"
                              className="sn-reader-btn"
                              disabled={officeActionBusy}
                              title="使用本机 Microsoft Office / WPS 打开此课程副本进行编辑"
                              onClick={() => void handleOpenOfficeLocally()}
                            >
                              本机打开
                            </button>
                            <button
                              type="button"
                              data-testid="office-sync-local-btn"
                              className="sn-reader-btn"
                              disabled={officeActionBusy}
                              title="同步本机编辑结果并刷新高保真预览"
                              onClick={() => void handleSyncOfficeLocal()}
                            >
                              刷新同步
                            </button>
                          </>
                        )}
                        {hasEmbeddedAssetCitation && matchingCitation && (
                          <div
                            className="sn-reader-view-switch"
                            role="group"
                            aria-label="证据阅读视图"
                          >
                            <button
                              type="button"
                              className="sn-reader-btn"
                              aria-pressed="false"
                              onClick={() => setOfficeCitationView("evidence")}
                            >
                              原图证据
                            </button>
                            <button
                              type="button"
                              className="sn-reader-btn is-active"
                              aria-pressed="true"
                              onClick={() => setOfficeCitationView("preview")}
                            >
                              {source.kind === "presentation" &&
                              matchingCitation.locator.kind === "slide"
                                ? `第 ${matchingCitation.locator.slide} 页幻灯片`
                                : "文档预览"}
                            </button>
                          </div>
                        )}
                      </div>
                    }
                  />
                </Suspense>
              </div>
            </div>
          ))}

        {source.kind === "spreadsheet" && (
          <SpreadsheetViewer
            notebookId={notebookId}
            sourceId={source.id}
            filename={source.filename}
            downloadUrl={downloadUrl}
            citationNavigation={citationIssue ? null : matchingCitation}
          />
        )}
      </div>
    </section>
  )
}
