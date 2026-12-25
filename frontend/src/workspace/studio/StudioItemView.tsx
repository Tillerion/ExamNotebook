import { lazy } from "react"
import { StudioKindIcon } from "../icons"
const AudioOverviewView=lazy(()=>import("../forge/AudioOverviewView").then(m=>({default:m.AudioOverviewView})))
const BookmarksView=lazy(()=>import("../forge/BookmarksView").then(m=>({default:m.BookmarksView})))
const CuratedReportView=lazy(()=>import("../forge/CuratedReportView").then(m=>({default:m.CuratedReportView})))
const ExamPaperView=lazy(()=>import("../forge/ExamPaperView").then(m=>({default:m.ExamPaperView})))
const FlashcardDeckView=lazy(()=>import("../forge/FlashcardDeckView").then(m=>({default:m.FlashcardDeckView})))
const ForgeLibraryView=lazy(()=>import("../forge/ForgeLibraryView").then(m=>({default:m.ForgeLibraryView})))
const InteractiveHtmlView=lazy(()=>import("../forge/InteractiveHtmlView").then(m=>({default:m.InteractiveHtmlView})))
const InteractiveQuizView=lazy(()=>import("../forge/InteractiveQuizView").then(m=>({default:m.InteractiveQuizView})))
const LearningAnalyticsView=lazy(()=>import("../forge/LearningAnalyticsView").then(m=>({default:m.LearningAnalyticsView})))
const MindMapView=lazy(()=>import("../forge/MindMapView").then(m=>({default:m.MindMapView})))
const MistakeBookView=lazy(()=>import("../forge/MistakeBookView").then(m=>({default:m.MistakeBookView})))
const PresentationView=lazy(()=>import("../forge/PresentationView").then(m=>({default:m.PresentationView})))
const StudyBookView=lazy(()=>import("../forge/StudyBookView").then(m=>({default:m.StudyBookView})))
import type { ForgeTutorAttachment, ForgeFeedItem, ForgeJob, ForgeJobKind, ForgeLibraryMode } from "../forge/forgeApi"
import type { ForgeLaunchIntent } from "../forge/forgeLaunchIntent"
import type { ForgeDifficulty, ForgeQuizDefaults } from "../settings/learningPersonalizationApi"
import { CourseMemoriesView } from "./CourseMemoriesView"
import { CourseOverviewView } from "./CourseOverviewView"
import { CourseCheckView } from "./CourseCheckView"
import {
  type StudioItem,
  type StudioNotebookSnapshot,
} from "./studioModel"

export interface ForgeAssetFocusTarget {
  mode: "create" | "view"
  id: string | null
  revision?: number | null
  nonce: number
}

export interface StudioItemViewProps {
  item: StudioItem
  notebook: StudioNotebookSnapshot
  defaultDifficulty?: ForgeDifficulty
  quizDefaults?: ForgeQuizDefaults
  quizRemediationPrompt?: string
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onLaunchForgeIntent?: (intent: Omit<ForgeLaunchIntent, "nonce">) => void
  forgeRefreshNonce?: number
  chapterJump?: { id: string; consume: () => void }
  focusTarget?: ForgeAssetFocusTarget | null
  onTargetTitle?: (title: string) => void
  onOpenCreate?: () => void
  onEditCourse?: () => void
  onNotebookUpdated?: (updated: StudioNotebookSnapshot) => void
  onForgeDataChanged?: () => void
  forgeJobs?: readonly ForgeJob[]
  onStartForgeJob?: (
    kind: ForgeJobKind,
    title: string,
    payload: Record<string, unknown>,
  ) => Promise<ForgeJob | void>
  onAskTutor?: (prompt: string, selection?: ForgeTutorAttachment) => void
  onOpenExam?: (assetId: string, title?: string) => void
  onOpenQuiz?: (quizId: string, title?: string) => void
  onOpenSource?: (sourceId: string, page?: number) => void
  onOpenConversationById?: (conversationId: string, title?: string) => void
  onOpenForgeModule?: (itemId: string) => void
  onPracticeWeakPoint?: (knowledgePoint: string) => void
  sourceVersion?: number
  onShowSources?: (sourceId?: string) => void
  onShowJobs?: () => void
  onShowProviders?: () => void
  libraryOpen?: { mode: ForgeLibraryMode; nonce: number }
  onOpenArtifact?: (entry: ForgeFeedItem) => void
  openItemsInNewTab?: boolean
}

export function StudioItemView({
  item,
  notebook,
  defaultDifficulty = "default",
  quizDefaults,
  quizRemediationPrompt = "",
  launchIntent = null,
  onClearLaunchIntent,
  onLaunchForgeIntent,
  forgeRefreshNonce = 0,
  chapterJump,
  focusTarget = null,
  onTargetTitle,
  onOpenCreate,
  onEditCourse,
  onNotebookUpdated,
  onForgeDataChanged,
  onStartForgeJob,
  forgeJobs,
  onAskTutor,
  onOpenExam,
  onOpenQuiz,
  onOpenSource,
  onOpenConversationById,
  onOpenForgeModule,
  onPracticeWeakPoint,
  sourceVersion,
  onShowSources,
  onShowJobs,
  onShowProviders,
  libraryOpen,
  onOpenArtifact,
  openItemsInNewTab = true,
}: StudioItemViewProps) {
  if (item.notebookId !== notebook.id) {
    return (
      <div className="sn-studio-view-empty" role="alert">
        <p>该 Forge 内容不属于当前课程。</p>
      </div>
    )
  }

  const isViewingArtifact = Boolean(focusTarget?.id) || focusTarget?.mode === "view"
  const startForgeJobVoid = onStartForgeJob
    ? async (kind: ForgeJobKind, title: string, payload: Record<string, unknown>): Promise<void> => {
        await onStartForgeJob(kind, title, payload)
      }
    : undefined

  if (item.kind === "exam-paper") {
    return (
      <ExamPaperView
        forgeJobs={forgeJobs}
        onAskTutor={onAskTutor}
        onOpenSource={onOpenSource}
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        defaultDifficulty={defaultDifficulty}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={openItemsInNewTab ? onOpenExam : undefined}
        focusNonce={focusTarget?.nonce ?? 0}
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        launchIntent={!isViewingArtifact && launchIntent?.target === "exam-paper" ? launchIntent : null}
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
      />
    )
  }

  if (item.kind === "quiz") {
    return (
      <InteractiveQuizView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        defaultDifficulty={defaultDifficulty}
        quizDefaults={quizDefaults}
        initialExtraPrompt={isViewingArtifact ? "" : quizRemediationPrompt}
        launchIntent={!isViewingArtifact && launchIntent?.target === "quiz" ? launchIntent : null}
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusSessionId={focusTarget?.id ?? null}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={openItemsInNewTab ? onOpenQuiz : undefined}
        focusNonce={focusTarget?.nonce ?? 0}
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        onOpenMistakes={() => onOpenForgeModule?.("mistakes")}
        onOpenSource={onOpenSource}
        onAskTutor={onAskTutor}
      />
    )
  }

  if (item.kind === "mistakes") {
    return (
      <MistakeBookView
        refreshNonce={forgeRefreshNonce}
        onOpenExam={onOpenExam}
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        onForgeDataChanged={onForgeDataChanged}
        onLaunchMistakeRetry={onOpenQuiz}
        onOpenSource={onOpenSource}
        onAskTutor={onAskTutor}
        launchIntent={launchIntent?.target === "mistakes" ? launchIntent : null}
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
      />
    )
  }

  if (item.kind === "flashcards") {
    return (
      <FlashcardDeckView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        defaultDifficulty={defaultDifficulty}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusNonce={focusTarget?.nonce ?? 0}
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        onOpenSource={onOpenSource}
        onAskTutor={onAskTutor}
        launchIntent={
          launchIntent?.target === "flashcards" &&
          !(isViewingArtifact && launchIntent.actionMode === "create")
            ? launchIntent
            : null
        }
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
      />
    )
  }

  if (item.kind === "interactive-html") {
    return (
      <InteractiveHtmlView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        focusRevision={focusTarget?.revision ?? null}
        focusNonce={focusTarget?.nonce ?? 0}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={
          openItemsInNewTab && onOpenArtifact
            ? (id, title) =>
                onOpenArtifact({
                  id,
                  kind: "interactive_html",
                  title: title ?? "交互式网页",
                  subtitle: "",
                  badge: "交互网页",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        forgeJobs={forgeJobs}
        onOpenSource={onOpenSource}
        launchIntent={
          !isViewingArtifact && launchIntent?.target === "interactive-html" ? launchIntent : null
        }
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
      />
    )
  }

  if (item.kind === "slides") {
    return (
      <PresentationView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        defaultDifficulty={defaultDifficulty}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        focusNonce={focusTarget?.nonce ?? 0}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={
          openItemsInNewTab && onOpenArtifact
            ? (id, title) =>
                onOpenArtifact({
                  id,
                  kind: "presentation",
                  title: title ?? "教学 PPT",
                  subtitle: "",
                  badge: "教学 PPT",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        forgeJobs={forgeJobs}
      />
    )
  }

  if (item.kind === "audio") {
    return (
      <AudioOverviewView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        focusNonce={focusTarget?.nonce ?? 0}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={
          openItemsInNewTab && onOpenArtifact
            ? (id, title) =>
                onOpenArtifact({
                  id,
                  kind: "audio_overview",
                  title: title ?? "音频概览",
                  subtitle: "",
                  badge: "音频概览",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
      />
    )
  }

  if (item.kind === "study-book") {
    return (
      <StudyBookView
        chapterJump={chapterJump}
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        focusNonce={focusTarget?.nonce ?? 0}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={
          openItemsInNewTab && onOpenArtifact
            ? (id, title) =>
                onOpenArtifact({
                  id,
                  kind: "study_book",
                  title: title ?? "精讲教材",
                  subtitle: "",
                  badge: "精讲教材",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        onOpenFeedItem={
          onOpenArtifact
            ? (entry) =>
                onOpenArtifact({
                  id: entry.id,
                  kind: entry.kind,
                  title: entry.title,
                  subtitle: "",
                  badge: "",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        onOpenSource={onOpenSource}
        onOpenConversationById={onOpenConversationById}
        onAskTutor={onAskTutor}
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={onStartForgeJob}
        forgeJobs={forgeJobs}
      />
    )
  }

  if (item.kind === "report") {
    return (
      <CuratedReportView onAskTutor={onAskTutor}
        onOpenSource={onOpenSource}
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        defaultDifficulty={defaultDifficulty}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={
          openItemsInNewTab && onOpenArtifact
            ? (id, title) =>
                onOpenArtifact({
                  id,
                  kind: "report",
                  title: title ?? "精选报告",
                  subtitle: "",
                  badge: "",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        focusNonce={focusTarget?.nonce ?? 0}
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        launchIntent={!isViewingArtifact && launchIntent?.target === "report" ? launchIntent : null}
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
      />
    )
  }

  if (item.kind === "mindmap") {
    return (
      <MindMapView
        forgeJobs={forgeJobs}
        onOpenSource={onOpenSource}
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        defaultDifficulty={defaultDifficulty}
        refreshNonce={forgeRefreshNonce}
        focusMode={focusTarget?.mode ?? "view"}
        focusAssetId={focusTarget?.id ?? null}
        onTargetTitle={onTargetTitle}
        onOpenCreate={onOpenCreate}
        onOpenItemInTab={
          openItemsInNewTab && onOpenArtifact
            ? (id, title) =>
                onOpenArtifact({
                  id,
                  kind: "mindmap",
                  title: title ?? "思维导图",
                  subtitle: "",
                  badge: "",
                  model: "",
                  updated_at: "",
                })
            : undefined
        }
        focusNonce={focusTarget?.nonce ?? 0}
        onForgeDataChanged={onForgeDataChanged}
        onStartForgeJob={startForgeJobVoid}
        onAskTutor={onAskTutor}
        launchIntent={!isViewingArtifact && launchIntent?.target === "mindmap" ? launchIntent : null}
        onClearLaunchIntent={onClearLaunchIntent}
        onBackToPath={() => onOpenForgeModule?.("course-memories")}
      />
    )
  }

  if (item.kind === "bookmarks") {
    return (
      <BookmarksView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        onOpenSource={onOpenSource}
        onAskTutor={onAskTutor}
        onForgeDataChanged={onForgeDataChanged}
      />
    )
  }

  if (item.kind === "analytics") {
    return (
      <LearningAnalyticsView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        onPracticeWeakPoint={onPracticeWeakPoint}
      />
    )
  }

  if (item.kind === "course-overview") {
    return (
      <CourseOverviewView
        key={notebook.id}
        notebook={notebook}
        onEditCourse={onEditCourse}
        onNotebookUpdated={onNotebookUpdated}
        onOpenForgeModule={onOpenForgeModule}
      />
    )
  }

  if (item.kind === "course-memories") {
    return (
      <CourseMemoriesView
        key={notebook.id}
        notebookId={notebook.id}
        notebookTitle={notebook.title}
        onAskTutor={onAskTutor}
        onOpenForgeModule={onOpenForgeModule}
        onPracticeWeakPoint={onPracticeWeakPoint}
        onLaunchForge={onLaunchForgeIntent}
      />
    )
  }

  if (item.kind === "workspace-status") {
    return <CourseCheckView key={notebook.id} notebook={notebook} jobs={forgeJobs}
      sourceVersion={sourceVersion} onShowSources={onShowSources} onShowJobs={onShowJobs} onShowProviders={onShowProviders} />
  }

  if (item.kind === "forge-library") {
    return <ForgeLibraryView key={`${notebook.id}:${libraryOpen?.nonce ?? 0}`}
      notebookId={notebook.id} notebookTitle={notebook.title} initialMode={libraryOpen?.mode}
      refreshNonce={forgeRefreshNonce} onOpen={onOpenArtifact} onOpenSource={onOpenSource} onChanged={onForgeDataChanged} />
  }

  return (
    <article className="sn-studio-view" aria-label={item.title}>
      <header className="sn-studio-view-head">
        <div className="sn-studio-view-title-row">
          <span className="sn-studio-view-icon">
            <StudioKindIcon kind={item.iconKind} size={18} />
          </span>
          <div>
            <h2 className="sn-studio-view-title">{item.title}</h2>
            <p className="sn-studio-view-meta">{item.subtitle}</p>
          </div>
        </div>
      </header>
    </article>
  )
}
