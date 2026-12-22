import { CourseCache } from "./CourseCache"
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from "react"
import {
  ArrowRight,
  BookOpen,
  ChevronRight, Image, ImageOff, NotebookPen,
  MessageSquare,
  Plus,
  SlidersHorizontal,
  Upload,
} from "lucide-react"
import { Button } from "../components/ui/button"
import { CourseArt } from "./CourseArt"
import { SourceKindIcon, StudioKindIcon } from "./icons"
import { FeedKindIcon } from "./forge/ForgeFeedList"
import type { ForgeFeedItem } from "./forge/forgeApi"
import type { Note } from "./journal/types"
import "./courseHome.css"
import type { Conversation } from "./journal"
import { loadReadingPosition } from "./sources/readingPosition"
import { uploadSource } from "./sources/sourcesApi"
import type { SourceItem, SourceKind } from "./sources/types"
import type { ForgeDifficulty } from "./settings/learningPersonalizationApi"

export interface ForgeCourseSummary {
  indexed_sources: number
  due_flashcards: number
  active_mistakes: number
  quiz_accuracy_7d: number | null
  exam_papers_count: number
  reports_count: number
  mindmaps_count: number
  bookmarks_count: number
  generated_count?: number
}

export type ForgeModuleShortcut =
  | "exam_paper"
  | "quiz"
  | "flashcards"
  | "mindmap"
  | "mistakes"
  | "report"
  | "analytics"
  | "bookmarks"

export interface CourseStartHubProps {
  notebookId: string
  notebookTitle: string
  sources: readonly SourceItem[]
  conversations: readonly Conversation[]
  notes: Pick<Note, "id" | "title" | "updated_at">[]
  feed: ForgeFeedItem[]
  chapter?: { title: string; index: number; book: ForgeFeedItem }
  courseArt: boolean
  onToggleArt: () => void
  onOpenNote: (id: string) => void
  onOpenResult: (item: ForgeFeedItem) => void
  onOpenLibrary: () => void
  difficulty: ForgeDifficulty
  forgeSummary?: ForgeCourseSummary | null
  creatingQuickConv: boolean
  onCreateConversation: () => void
  onOpenConversations: () => void
  onOpenNotes: () => void
  onOpenSource: (sourceId: string) => void
  onOpenConversation: (conversation: Conversation) => void
  onOpenDifficultySettings: () => void
  onSourcesUploaded: () => void
  onOpenForgeModule?: (module: ForgeModuleShortcut) => void
  onOpenForgeRail: () => void
}

const DIFFICULTY_SHORT_LABELS: Record<ForgeDifficulty, string> = {
  default: "默认难度",
  L1: "L1 · 基础巩固",
  L2: "L2 · 标准常规",
  L3: "L3 · 进阶提升",
  L4: "L4 · 拔高拓展",
  L5: "L5 · 极难挑战",
}

const SOURCE_KIND_TAG: Record<SourceKind, string> = {
  pdf: "PDF",
  markdown: "MD",
  text: "TXT",
  image: "IMG",
  document: "DOC",
  presentation: "PPT",
  spreadsheet: "XLS",
}

function formatRelativeTime(iso: string | undefined | null): string {
  if (!iso) return ""
  const ts = Date.parse(iso)
  if (!Number.isFinite(ts)) return ""
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000))
  if (diffSec < 60) return "刚刚"
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)} 分钟前`
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)} 小时前`
  const days = Math.floor(diffSec / 86400)
  if (days < 7) return `${days} 天前`
  const d = new Date(ts)
  return `${d.getMonth() + 1}/${d.getDate()}`
}

function indexStatusLabel(status: string): string {
  switch (status) {
    case "ready":
      return "已索引"
    case "indexing":
      return "索引中"
    case "failed":
      return "索引失败"
    case "no_text":
      return "无文本"
    default:
      return "未索引"
  }
}

export function CourseStartHub({
  notebookId,
  notebookTitle,
  sources,
  conversations,
  notes, feed, chapter, courseArt, onToggleArt, onOpenNote, onOpenResult, onOpenLibrary,
  difficulty,
  forgeSummary = null,
  creatingQuickConv,
  onCreateConversation,
  onOpenConversations,
  onOpenNotes,
  onOpenSource,
  onOpenConversation,
  onOpenDifficultySettings,
  onSourcesUploaded,
  onOpenForgeModule,
  onOpenForgeRail,
}: CourseStartHubProps) {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [dragActive, setDragActive] = useState(false)
  const [uploadingCount, setUploadingCount] = useState(0)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [uploadNotice, setUploadNotice] = useState<string | null>(null)

  useEffect(() => {
    setUploadError(null)
    setUploadNotice(null)
    setDragActive(false)
  }, [notebookId])

  const regularSources = useMemo(
    () => sources.filter((s) => !s.note_id),
    [sources],
  )

  const sortedConversations = useMemo(
    () =>
      [...conversations].sort((a, b) =>
        (b.updated_at || b.created_at || "").localeCompare(
          a.updated_at || a.created_at || "",
        ),
      ),
    [conversations],
  )

  const sortedSources = useMemo(
    () =>
      [...regularSources].sort((a, b) =>
        (b.created_at || "").localeCompare(a.created_at || ""),
      ),
    [regularSources],
  )

  const reading = sortedSources.map(source => ({
    source, page: loadReadingPosition(notebookId, source.id, source.version),
  })).find(item => item.page)
  const recent = [
    ...sortedSources.map(src => ({
      id: "src:" + src.id, title: src.filename, type: "课程资料", time: src.created_at,
      icon: <SourceKindIcon kind={src.kind} />, open: () => onOpenSource(src.id),
    })),
    ...sortedConversations.map(c => ({
      id: "chat:" + c.id, title: c.title || "未命名会话", type: "课程对话", time: c.updated_at || c.created_at,
      icon: <MessageSquare size={16} color="var(--sn-icon-blue)" />, open: () => onOpenConversation(c),
    })),
    ...feed.map(entry => ({
      id: entry.kind + ":" + entry.id, title: entry.title, type: "学习成果", time: entry.updated_at,
      icon: <FeedKindIcon kind={entry.kind} />, open: () => onOpenResult(entry),
    })),
    ...notes.map(note => ({
      id: "note:" + note.id, title: note.title, type: "课堂笔记", time: note.updated_at,
      icon: <NotebookPen size={16} />, open: () => onOpenNote(note.id),
    })),
  ].sort((a, b) => (Date.parse(b.time || "") || 0) - (Date.parse(a.time || "") || 0)).slice(0, 6)
  const resume = chapter ? {
    label: `继续阅读 · 第 ${chapter.index} 章`, title: chapter.title, detail: chapter.book.title,
    open: () => onOpenResult(chapter.book),
  } : reading ? {
    label: `继续阅读 · 第 ${reading.page} 页`, title: reading.source.filename,
    detail: `${SOURCE_KIND_TAG[reading.source.kind]} · ${indexStatusLabel(reading.source.index_status)}`,
    open: () => onOpenSource(reading.source.id),
  } : recent[0] && {
    label: recent[0].type, title: recent[0].title, detail: formatRelativeTime(recent[0].time), open: recent[0].open,
  }

  const handleFilesSelected = useCallback(
    async (files: FileList | File[] | null) => {
      if (!files || files.length === 0) return
      const fileArray = Array.from(files)
      setUploadError(null)
      setUploadNotice(null)
      setUploadingCount(fileArray.length)
      let okCount = 0
      const failed: string[] = []
      for (const file of fileArray) {
        try {
          await uploadSource(notebookId, file)
          okCount += 1
        } catch (err) {
          const msg = err instanceof Error ? err.message : "上传失败"
          failed.push(`${file.name}（${msg}）`)
        }
      }
      setUploadingCount(0)
      if (okCount > 0) {
        onSourcesUploaded()
        setUploadNotice(`已导入 ${okCount} 份资料`)
      }
      if (failed.length > 0) {
        setUploadError(`部分文件未导入：${failed.join("；")}`)
      }
    },
    [notebookId, onSourcesUploaded],
  )

  const handleDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      event.preventDefault()
      setDragActive(false)
      if (event.dataTransfer?.files?.length) {
        void handleFilesSelected(event.dataTransfer.files)
      }
    },
    [handleFilesSelected],
  )

  const triggerFilePicker = useCallback(() => {
    fileInputRef.current?.click()
  }, [])

  const isEmptyCourse = recent.length === 0

  const handleLaunchForge = (module: ForgeModuleShortcut) => {
    if (onOpenForgeModule) {
      onOpenForgeModule(module)
    } else {
      onOpenForgeRail()
    }
  }

  const accuracyDisplay =
    forgeSummary && forgeSummary.quiz_accuracy_7d !== null
      ? `${Math.round(forgeSummary.quiz_accuracy_7d * 100)}%`
      : "—"

  return (
    <div
      className="sn-start-hub"
      data-testid="course-start-hub"
      data-empty-course={isEmptyCourse ? "true" : "false"}
    >
      <input
        ref={fileInputRef}
        type="file"
        multiple
        className="sn-sr-only"
        aria-label="选择要导入的课程资料"
        onChange={(e) => {
          const files = e.target.files
          void handleFilesSelected(files)
          e.target.value = ""
        }}
      />

      <div className="sn-start-hub-inner">
        <header className="sn-home-heading">
          <h1>{notebookTitle}</h1>
          <button type="button" className="sn-icon-btn" aria-pressed={courseArt}
            title={courseArt ? "隐藏课程插画" : "显示课程插画"} onClick={onToggleArt}>
            {courseArt ? <ImageOff size={16}/> : <Image size={16}/>}
          </button>
          <div className="sn-offline-actions" key={notebookId}>
            <CourseCache course={notebookId} title={notebookTitle}/>
          </div>
          <button className="sn-home-action" onClick={onOpenNotes}><NotebookPen size={16}/>课堂笔记</button>
        </header>

        {resume && <section className="sn-start-hub-resume">
          <div>
            <span><BookOpen size={16}/>{resume.label}</span>
            <h2>{resume.title}</h2>
            <p>{resume.detail}</p>
            <Button onClick={resume.open}>继续学习 <ArrowRight size={16}/></Button>
          </div>
          {courseArt && <CourseArt title={notebookTitle} />}
        </section>}

        {!regularSources.length && <section className={`sn-home-drop${dragActive ? " is-active" : ""}`}
          onDragOver={e => { e.preventDefault(); setDragActive(true) }}
          onDragLeave={() => setDragActive(false)} onDrop={handleDrop}>
          <Upload size={21}/>
          <strong>拖入课件、真题或笔记，开始学习</strong>
          <p>支持 PDF、Office 文档、Markdown 和图片</p>
          <Button variant="outline" disabled={uploadingCount > 0} onClick={triggerFilePicker}>选择本地文件导入</Button>
        </section>}
        {(uploadNotice || uploadError || uploadingCount > 0) &&
          <p role="status">{uploadError || (uploadingCount ? `正在导入 ${uploadingCount} 份资料…` : uploadNotice)}</p>}

        {forgeSummary && !isEmptyCourse && <section>
          <div className="sn-home-heading"><h2>今日复习</h2>
            <button className="sn-home-action" onClick={() => handleLaunchForge("analytics")}>查看学情 <ChevronRight size={14}/></button>
          </div>
          <div className="sn-home-review">
            <button onClick={() => handleLaunchForge("flashcards")}>
              <StudioKindIcon kind="flashcards" size={22}/><span>记忆卡复习<small>{forgeSummary.due_flashcards} 张待复习</small></span><ChevronRight size={15}/>
            </button>
            <button onClick={() => handleLaunchForge("mistakes")}>
              <StudioKindIcon kind="mistakes" size={22}/><span>错题重练<small>{forgeSummary.active_mistakes} 道错题</small></span><ChevronRight size={15}/>
            </button>
          </div>
        </section>}

        {!!recent.length && <section>
          <div className="sn-home-heading"><h2>最近学习</h2>
            <button className="sn-home-action" onClick={onOpenLibrary}>全部成果 <ChevronRight size={14}/></button>
          </div>
          <div className="sn-home-recent">
            {recent.map(item => <button key={item.id} title={item.title} onClick={item.open}>
              {item.icon}<span>{item.title}</span><small>{item.type}</small><time>{formatRelativeTime(item.time)}</time>
            </button>)}
          </div>
        </section>}
        <footer>
          <Button variant="outline" disabled={creatingQuickConv} onClick={onCreateConversation}><Plus size={15}/>{creatingQuickConv ? "创建中…" : "新建会话"}</Button>
          <button className="sn-home-action" disabled={!!uploadingCount} onClick={triggerFilePicker}><Upload size={15}/>导入资料</button>
          <button className="sn-home-action" onClick={onOpenConversations}>对话列表</button>
          <button className="sn-home-action" onClick={() => handleLaunchForge("quiz")}>随堂测验 · 近 7 天正确率 {accuracyDisplay}</button>
          <button className="sn-home-action" onClick={onOpenDifficultySettings}><SlidersHorizontal size={15}/>{DIFFICULTY_SHORT_LABELS[difficulty]}</button>
          <p>已索引 {regularSources.filter(s => s.index_status === "ready").length} / {regularSources.length} 份资料 · {conversations.length} 个会话 · {notes.length} 篇笔记</p>
        </footer>
      </div>
    </div>
  )
}

export { BookOpen, MessageSquare }
