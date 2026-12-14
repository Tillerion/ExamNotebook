import { useEffect, useState } from "react"
import {
  AlertCircle,
  BookMarked, SlidersHorizontal, ArrowUp, ArrowDown, GripVertical,
  CheckCircle2,
  ChevronRight,
  Eye,
  EyeOff,
  Grid2X2,
  Loader2,
  X,
} from "lucide-react"
import { Card, CardContent, CardHeader, CardTitle } from "../../components/ui"
import { PaperFoldLoader } from "../motion"
import type { ForgeFeedItem, ForgeJob, ForgeLibraryMode } from "../forge/forgeApi"
import { isActiveForgeJob } from "../forge/forgeApi"
import { ForgeFeedList, forgeColorTone } from "../forge/ForgeFeedList"
import { ForgeLibraryView } from "../forge/ForgeLibraryView"
import { useForgeShowSources } from "../forge/SourceChip"
import { StudioKindIcon } from "../icons"
import {
  serializeStudioDragPayload,
  type StudioItem,
} from "./studioModel"
import "../forge/forge.css"
import { DEFAULT_PREFERENCES } from "../preferences"
import { ChatSheet } from "../journal/ChatSheet"

const CREATE_FIRST_FORGE_IDS = new Set([
  "exam-paper",
  "quiz",
  "flashcards",
  "report",
  "mindmap",
  "interactive-html",
  "slides",
  "audio",
  "study-book",
])

function formatElapsed(isoStart: string, nowMs: number): string {
  const startMs = Date.parse(isoStart)
  if (Number.isNaN(startMs)) return "制作中"
  const sec = Math.max(0, Math.floor((nowMs - startMs) / 1000))
  const mm = String(Math.floor(sec / 60)).padStart(2, "0")
  const ss = String(sec % 60).padStart(2, "0")
  return `已耗时 ${mm}:${ss}`
}

const COMPACT_TILE_LABELS: Record<string, string> = {
  "exam-paper": "模拟试卷",
  quiz: "随堂测验",
  flashcards: "记忆卡",
  report: "精选报告",
  mindmap: "思维导图",
  "interactive-html": "交互网页",
  slides: "教学 PPT",
  audio: "音频概览",
  "study-book": "精讲教材",
  mistakes: "错题本",
  bookmarks: "收藏夹",
  analytics: "学习分析",
}

export interface StudioPanelProps {
  favoritesStatus?: "loading" | "idle" | "saving" | "error" | "offline"
  favorites?: string[]
  onFavoritesChange?: (next: string[]) => void
  notebookId: string | null
  progress?: { completed: number; total: number; title?: string }
  notebookTitle?: string
  libraryRefreshNonce?: number
  notebookArchived: boolean
  loading: boolean
  items: readonly StudioItem[]
  openItemIds: ReadonlySet<string>
  activeItemId: string | null
  activeResultId?: string | null
  forgeFeed?: readonly ForgeFeedItem[]
  forgeFeedTotal?: number
  forgeJobs?: readonly ForgeJob[]
  onOpenItem: (item: StudioItem, opts?: { preferCreate?: boolean }) => void
  onPinItem?: (item: StudioItem) => void
  onOpenFeedItem?: (item: ForgeFeedItem) => void
  onOpenPublishedSource?: (id: string) => void
  onForgeDataChanged?: () => void
  onCancelForgeJob?: (jobId: string) => void
  onDismissForgeJob?: (jobId: string) => void
  onRetryForgeJob?: (jobId: string) => void
  onOpenForgeJob?: (job: ForgeJob) => void
  onOpenLibrary?: (mode: ForgeLibraryMode) => void
  onOpenObsidianSync?: () => void
}

export function StudioPanel({
  favorites: primary = DEFAULT_PREFERENCES.forgeTools, onFavoritesChange, favoritesStatus,
  notebookId,
  progress,
  notebookTitle,
  libraryRefreshNonce,
  notebookArchived,
  loading,
  items,
  openItemIds,
  activeItemId, activeResultId,
  forgeFeed = [],
  forgeFeedTotal,
  forgeJobs = [],
  onOpenItem,
  onPinItem,
  onOpenFeedItem,
  onOpenPublishedSource,
  onForgeDataChanged,
  onCancelForgeJob,
  onDismissForgeJob,
  onRetryForgeJob,
  onOpenForgeJob,
  onOpenLibrary,
  onOpenObsidianSync,
}: StudioPanelProps) {
  const [showSources, setShowSources] = useForgeShowSources()
  const [customizing, customize] = useState(false)
  const [libraryMode, setLibraryMode] = useState<ForgeLibraryMode>("all")
  const move = (from: number, to: number) => {
    if (from < 0 || to < 0 || from === to || to >= primary.length) return
    const order = primary.slice()
    order.splice(to, 0, ...order.splice(from, 1))
    onFavoritesChange?.(order)
  }
  const coreItems = items.filter(item => CREATE_FIRST_FORGE_IDS.has(item.id))
    .sort((a, b) => (primary.indexOf(a.id) + 1 || Infinity) - (primary.indexOf(b.id) + 1 || Infinity))
  const featuredPathItem = items.find((item) => item.id === "course-memories") ?? null
  const analytics = items.find(item => item.id === "analytics")
  const shownRefineAssets = new Set<string>()
  const visibleJobs = forgeJobs.filter((job) => {
    if (!job.target_asset_id) return isActiveForgeJob(job) || job.state === "failed" || job.state === "cancelled"
    if (shownRefineAssets.has(job.target_asset_id)) return false
    shownRefineAssets.add(job.target_asset_id)
    return true
  })
  const hasRunningJobs = visibleJobs.some(isActiveForgeJob)
  const [nowMs, setNowMs] = useState(() => Date.now())

  useEffect(() => {
    if (!hasRunningJobs) return
    setNowMs(Date.now())
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [hasRunningJobs])

  const renderTile = (item: StudioItem) => {
    const isOpen = openItemIds.has(item.id)
    const isActive = activeItemId === item.id
    return (
      <button
        key={`${item.notebookId}:${item.id}`}
        type="button"
        draggable
        className={`sn-forge-tool-tile${isActive ? " is-active" : ""}${isOpen ? " is-open" : ""}`}
        aria-current={isActive ? "true" : undefined}
        data-studio-item-id={item.id}
        title={`${item.title} — ${item.subtitle}`}
        onDragStart={(event) => {
          event.dataTransfer.effectAllowed = "copy"
          event.dataTransfer.setData(
            "application/x-examnotebook-studio-item",
            serializeStudioDragPayload(item),
          )
        }}
        onClick={() =>
          onOpenItem(item, {
            preferCreate: CREATE_FIRST_FORGE_IDS.has(item.id),
          })
        }
        onDoubleClick={() => onPinItem?.(item)}
      >
        <span
          className={`sn-forge-tool-tile-icon sn-forge-tone-${forgeColorTone(item.id)}`}
          aria-hidden="true"
        >
          <StudioKindIcon kind={item.iconKind} size={15} />
        </span>
        <span className="sn-forge-tool-tile-title">
          {COMPACT_TILE_LABELS[item.id] ?? item.title}
        </span>
        {isOpen && (
          <span className="sn-studio-open-dot" title="已在中间标签打开" />
        )}
      </button>
    )
  }

  return (
    <div className="sn-studio-content sn-forge-panel sn-forge-two-zone">
      {loading ? (
        <div className="sn-empty-inline" role="status">
          正在加载…
        </div>
      ) : !notebookId ? (
        <div className="sn-empty-inline">选择或新建课程后查看 Forge。</div>
      ) : notebookArchived ? (
        <div className="sn-empty-inline">课程已归档，恢复后可打开 Forge 内容。</div>
      ) : (
        <>
          {/* Zone 1: Compact Functional Launchers */}
          <Card className="sn-forge-index-card sn-forge-zone-tools">
            <CardHeader className="pb-1.5">
              <CardTitle className="flex items-center gap-1.5">
                <span>新建学习内容</span>
                {onFavoritesChange && <button className="sn-icon-btn" title="自定义常用工具" disabled={favoritesStatus === "loading"} onClick={() => customize(true)}>
                  <SlidersHorizontal size={15}/>
                </button>}
              </CardTitle>
              <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <button
                  type="button"
                  className={`sn-forge-sources-toggle${showSources ? " is-on" : ""}`}
                  title={
                    showSources
                      ? "当前显示 Forge 产物来源出处，点击隐藏"
                      : "当前隐藏 Forge 产物来源出处（纯净阅读），点击开启显示"
                  }
                  aria-pressed={showSources}
                  data-testid="forge-show-sources-toggle"
                  onClick={() => setShowSources(!showSources)}
                >
                  {showSources ? <Eye size={12} /> : <EyeOff size={12} />}
                  <span>{showSources ? "显来源" : "隐来源"}</span>
                </button>

              </div>
            </CardHeader>
            <CardContent className="pt-0">
              <section className="sn-studio-section" aria-label="Forge 内容列表">
                {favoritesStatus === "error" && <p role="alert">常用工具未保存到工作区。<button className="sn-btn" onClick={() => onFavoritesChange?.(primary)}>重试</button></p>}
                <div className="sn-forge-tool-grid">
                  {coreItems.filter(item => primary.includes(item.id)).map(renderTile)}
                </div>
                {coreItems.some(item => !primary.includes(item.id)) && <details className="sn-home-tools">
                  <summary><Grid2X2 size={15}/>全部生成工具 <span>{coreItems.length}</span><ChevronRight size={15}/></summary>
                  <div className="sn-forge-tool-grid">
                    {coreItems.filter(item => !primary.includes(item.id)).map(renderTile)}
                  </div>
                </details>}
                {customizing && onFavoritesChange &&
                  <ChatSheet dismiss={() => customize(false)} className="sn-tool-editor" aria-label="常用生成工具">
                    <header><strong>常用生成工具</strong>
                      <button className="sn-icon-btn" aria-label="关闭" onClick={() => customize(false)}><X size={16}/></button>
                    </header>
                    <p>勾选后在所有课程显示。拖动或用方向键调整顺序。</p>
                    {favoritesStatus === "error" && <p role="alert">常用工具未保存。<button className="sn-btn" onClick={() => onFavoritesChange(primary)}>重试</button></p>}
                    {favoritesStatus === "offline" && <p role="alert">读取工作区偏好失败，继续编辑会以当前顺序保存。</p>}
                    {coreItems.map(item => {
                      const i = primary.indexOf(item.id)
                      const checked = i >= 0
                      return <div key={item.id} draggable={checked}
                        onDragStart={e => e.dataTransfer.setData("application/x-sn-tool", item.id)}
                        onDragOver={e => { if (checked) e.preventDefault() }}
                        onDrop={e => { e.preventDefault(); move(primary.indexOf(e.dataTransfer.getData("application/x-sn-tool")), i) }}
                        onKeyDown={e => {
                          if (checked && ["ArrowUp", "ArrowDown"].includes(e.key)) {
                            e.preventDefault()
                            move(i, i + (e.key === "ArrowUp" ? -1 : 1))
                          }
                        }}>
                        <GripVertical size={15}/>
                        <label><input type="checkbox" checked={checked}
                          onChange={() => onFavoritesChange(checked ? primary.filter(id => id !== item.id) : [...primary, item.id])}/>
                          <StudioKindIcon kind={item.iconKind}/>{item.title}</label>
                        {checked && <>
                          <button className="sn-icon-btn" aria-label={"上移" + item.title} disabled={!i} onClick={() => move(i,i-1)}><ArrowUp size={16}/></button>
                          <button className="sn-icon-btn" aria-label={"下移" + item.title} disabled={i === primary.length-1} onClick={() => move(i,i+1)}><ArrowDown size={16}/></button>
                        </>}
                      </div>
                    })}
                    <footer>
                      <button className="sn-btn" onClick={() => onFavoritesChange(coreItems.map(item => item.id))}>全部显示</button>
                      <button className="sn-btn" onClick={() => onFavoritesChange([])}>全部收起</button>
                      <button className="sn-btn" onClick={() => onFavoritesChange(DEFAULT_PREFERENCES.forgeTools)}>恢复默认</button>
                      <button className="sn-btn sn-btn-primary" disabled={favoritesStatus === "saving" || favoritesStatus === "error"} onClick={() => customize(false)}>完成</button>
                    </footer>
                  </ChatSheet>}
              </section>
            </CardContent>
          </Card>

          {/* Zone 2: Live Progress Bar for Background Generation Jobs */}
          {visibleJobs.length > 0 && (
            <section
              className="sn-forge-progress-zone"
              aria-label="制作进度"
              data-testid="forge-progress-zone"
            >
              {visibleJobs.map((job) => {
                const isFailed = job.state === "failed"
                const running = isActiveForgeJob(job)
                const isBookJob =
                  job.kind === "study_book_outline" ||
                  job.kind === "study_book_compile_all" ||
                  job.kind === "study_book_compile_chapter"
                const canRetry = onRetryForgeJob && (isFailed || job.state === "cancelled")
                return (
                  <div
                    key={job.id}
                    className={`sn-forge-job-card${isFailed ? " is-failed" : ""}`}
                    role={isFailed ? "alert" : "status"}
                  >
                    <div className="sn-forge-job-head">
                      <span className="sn-forge-job-title-row">
                        {isFailed ? (
                          <AlertCircle className="h-3.5 w-3.5 text-red-500 shrink-0" />
                        ) : running ? (
                          <PaperFoldLoader size={18} label="正在制作" />
                        ) : null}
                        <span className="sn-forge-job-title">{job.title}</span>
                      </span>
                      {canRetry && <button type="button" className="sn-forge-job-action" onClick={() => onRetryForgeJob?.(job.id)}>重试</button>}
                      {job.state === "completed" && (
                        <button type="button" className="sn-forge-job-action" onClick={() => onOpenForgeJob?.(job)}>
                          {isBookJob ? "查看教材" : "打开新版"}
                        </button>
                      )}
                      {!running ? (
                        <button
                          type="button"
                          className="sn-forge-job-action"
                          aria-label="关闭任务提示"
                          onClick={() => onDismissForgeJob?.(job.id)}
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      ) : (
                        <button
                          type="button"
                          className="sn-forge-job-cancel"
                          onClick={() => onCancelForgeJob?.(job.id)}
                        >
                          取消
                        </button>
                      )}
                    </div>
                    {running && (
                      <div className="sn-forge-job-bar-track is-indeterminate" aria-hidden="true">
                        <div className="sn-forge-job-bar-indeterminate" />
                      </div>
                    )}
                    <div className="sn-forge-job-meta">
                      <span
                        className="sn-forge-job-stage"
                        title={isFailed ? (job.error_message || "生成失败") : job.stage_label || "正在制作中…"}
                      >
                        {isFailed ? (job.error_message || "生成失败") : job.stage_label || "正在制作中…"}
                      </span>
                      {running && (
                        <span className="sn-forge-job-pct">
                          {formatElapsed(job.created_at, nowMs)}
                        </span>
                      )}
                    </div>
                    {job.model_label && !isFailed && (
                      <div className="sn-forge-job-model">{job.model_label}</div>
                    )}
                  </div>
                )
              })}
            </section>
          )}

          {/* Zone 3: Unified Generated Content Feed */}
          <Card className="sn-forge-index-card sn-forge-zone-feed">
            <CardHeader className="pb-1.5">
              <CardTitle className="flex items-center gap-1.5">
                <CheckCircle2 className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                <span>学习成果</span>
              </CardTitle>
              {onOpenLibrary && <select className="sn-library-choice" aria-label="浏览学习成果"
                value="" onChange={e => {
                  const mode = e.target.value as ForgeLibraryMode
                  setLibraryMode(mode)
                  onOpenLibrary(mode)
                }}>
                <option value="" disabled hidden>{libraryMode === "folders" ? "我的文件夹" : libraryMode === "types" ? "按类型" : "全部 · " + (forgeFeedTotal ?? forgeFeed.length)}</option>
                <option value="all">全部</option><option value="types">按类型</option><option value="folders">我的文件夹</option>
              </select>}
            </CardHeader>
            <CardContent className="pt-0">
              {!onOpenLibrary ? <ForgeLibraryView key={notebookId} notebookId={notebookId} notebookTitle={notebookTitle ?? ""}
                embedded refreshNonce={libraryRefreshNonce} onOpen={onOpenFeedItem} onOpenSource={onOpenPublishedSource}
                onChanged={onForgeDataChanged} /> : forgeFeed.length === 0 ? (
                <p className="sn-forge-feed-empty">
                  选一种学习工具开始，完成后会显示在这里。
                </p>
              ) : (
                <ForgeFeedList notebookId={notebookId} entries={forgeFeed} activeResultId={activeResultId}
                  onOpen={onOpenFeedItem} onOpenSource={onOpenPublishedSource} onChanged={onForgeDataChanged} />
              )}
            </CardContent>
          </Card>
          <footer className="sn-forge-foot">
            <nav>
              {analytics && <button className="sn-btn sn-btn-ghost sn-btn-sm" data-studio-item-id={analytics.id}
                draggable onDragStart={e => e.dataTransfer.setData("application/x-examnotebook-studio-item", serializeStudioDragPayload(analytics))}
                onDoubleClick={() => onPinItem?.(analytics)} onClick={() => onOpenItem(analytics)}>
                <StudioKindIcon kind={analytics.iconKind}/>{analytics.title}</button>}
              {onOpenObsidianSync && !notebookArchived && <button className="sn-btn sn-btn-ghost sn-btn-sm" title="同步至 Obsidian"
                data-testid="studio-obsidian-sync-btn" onClick={onOpenObsidianSync}><BookMarked size={14}/>Obsidian 同步</button>}
            </nav>
            {progress && <div title={progress.title}>
              <span>教材进度</span><span>{progress.completed} / {progress.total} 章</span>
              <progress aria-label="教材已读章节" value={progress.completed} max={progress.total}/>
            </div>}
                {featuredPathItem && (
                  <button
                    key={`${featuredPathItem.notebookId}:${featuredPathItem.id}`}
                    type="button"
                    draggable
                    className={`sn-forge-featured-entry${activeItemId === featuredPathItem.id ? " is-active" : ""}${openItemIds.has(featuredPathItem.id) ? " is-open" : ""}`}
                    aria-current={activeItemId === featuredPathItem.id ? "true" : undefined}
                    data-studio-item-id={featuredPathItem.id}
                    data-testid="studio-featured-learning-path"
                    title={featuredPathItem.subtitle}
                    onDragStart={(event) => {
                      event.dataTransfer.effectAllowed = "copy"
                      event.dataTransfer.setData(
                        "application/x-examnotebook-studio-item",
                        serializeStudioDragPayload(featuredPathItem),
                      )
                    }}
                    onClick={() => onOpenItem(featuredPathItem)}
                    onDoubleClick={() => onPinItem?.(featuredPathItem)}
                  >
                    <span className="sn-forge-featured-icon" aria-hidden="true">
                      <StudioKindIcon kind={featuredPathItem.iconKind} size={15} />
                    </span>
                    <span className="sn-forge-featured-copy">
                      <span className="sn-forge-featured-title">{featuredPathItem.title}</span>

                    </span>
                    {openItemIds.has(featuredPathItem.id) && (
                      <span className="sn-studio-open-dot" title="已在中间标签打开" />
                    )}
                    <ChevronRight size={14} className="sn-forge-featured-chevron" aria-hidden="true" />
                  </button>
                )}

          </footer>
        </>
      )}
    </div>
  )
}
