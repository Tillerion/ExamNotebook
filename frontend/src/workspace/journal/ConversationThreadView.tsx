import { DIRECTORY_READY } from "../forge/forgeModelCatalog"
import {useConversationRead,useConversationRefresh} from "./conversationSync"
import { HotPreview } from "../HotPreview"
import { useTabWork } from "../tabs/tabProtection"
import {PhotoStudio} from "./PhotoStudio"

import { composerModelLabel, modelLabel } from "../modelLabel"
import {effortTitle} from "../efforts"
import {trackEmpty} from "./emptyConversation"
import { useSyncExternalStore as useSearchPermission } from "react"
import { storage, account, remote, isPersonalCloud, supports, canSearch, subscribe as subscribePermission } from "../../cloud/client"
import { WorkspaceImage } from "../../cloud/Media"
import { createPortal } from "react-dom"
import { ChatSheet } from "./ChatSheet"
import { WebReferences, WebToggle, searchChoice, webSelection, type WebConsent } from "./WebSearch"
import {
  BackupModelPeekButton,
  BackupNoticeSlot,
  useBackupNoticeAutoDismiss,
} from "./BackupModelNotice"
import type { SearchConfig } from "../settings/providerHubApi"
import type { KnowledgeProviderCapability } from "./types"
import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
} from "react"
import {
  IconArrowUp,
  IconChevronDown,
  IconEdit,
  IconFolder,
  IconFolderNotes,
  IconPlus,
  IconRefresh,
  IconStop,
} from "../icons"
import { ChatImagePreview } from "./ChatImagePreview"
import {
  ChatReasoningBlock,
  CopyMorphButton,
  DotFieldLoader,
  NotchSlider,
  prefersReducedMotion,
  safeAnimate,
  ScrollToBottomPill,
  nextScrollToBottomVisible,
  TagPicker,
} from "../motion"
import { createFlashcard } from "../forge/forgeApi"
import { consumeForgeTutorDraft, FORGE_PREFILL_EVENT } from "../forge/ReaderSelectionToolbar"
import { copyTextSafely, extractSelectedText } from "../selection"
import type { ForgeTutorAttachment } from "../forge/forgeApi"
import { evidenceTerms, highlightEvidenceText } from "../markdown/evidenceHighlights"
import {
  Archive,
  BookMarked,
  BookOpen,
  BookmarkPlus,
  Check,
  CheckSquare,
  Compass,
  Copy,
  Eye,
  FileText,
  GitBranch,
  GitFork,
  Layers,
  Menu, MoreHorizontal, Plus, SquarePen, Maximize2, MessagesSquare, ListChecks, Download, Cpu,
  Search,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
  TrendingUp,
  Camera, Paperclip,
} from "lucide-react"
import { ChatMistakeImportModal } from "./ChatMistakeImportModal"
import { ModelOption } from "../settings/ModelOption"
import { ProviderBrandIcon } from "../settings/ProviderBrandIcon"
import { ACCEPTED_SOURCE_EXTENSIONS, getIndexStatusLabel, normalizeIndexStatus } from "../sources/formatters"
import {
  beginSourcesListFetch,
  getCachedSourceFolders,
  getCachedSources,
  setCachedSourceFolders,
  setCachedSources,
  SOURCES_UPDATED_EVENT,
  subscribeSourceFoldersCache,
  subscribeSourcesCache,
} from "../sources/sourceCache"
import { groupSourceItems } from "../sources/sourceGroups"
import { indexSource, listSourceFolders, listSources, uploadSource } from "../sources/sourcesApi"
import type { SourceFolder, SourceItem } from "../sources/types"
import {
  cancelConversationTurn,
  compactConversationContext,
  deleteChatAttachment,
  formatCitationLocator,
  formatErrorMessage,
  formatTimestamp,
  formatVersionStyleTag,
  getConversationContext,
  getKnowledgeModelCatalog,
  getKnowledgeProviderCapability,
  getProviderLabel,
  getTurnModeLabel,
  JournalApiError,
  listConversationMessages,
  listConversations,
  MAX_QUESTION_CHARS,
  MAX_SELECTED_SOURCES,
  mergeHistoryMessages,
  patchMessageUiState,
  regenerateConversationMessage,
  saveChatAttachmentToSources,
  startConversationTurn,
  switchMessageActiveVersion,
  unicodeLength,
  updateConversation,
  uploadChatAttachments,
  validateQuestionText,
} from "./api"
import {
  LearningBlocksView,
} from "./learning"
import {
  ContextUsageControl,
  distillTurnForTarget,
  ExportConversationDialog,
  extractCompletedTurns,
  formatReasoningEffortLabel,
  ModelSelectorBar,
  RichReplyV3View,
  SaveToNoteDialog,
  type SaveToNoteTurnItem,
} from "./rich"
import {
  DEFAULT_GENERATION_PARAMS,
  fetchGlobalLearningSettings,
  fetchNotebookComposerDefaults,
  fetchNotebookLearningSettings,
  LEARNING_SETTINGS_CHANGED_EVENT,
  type GenerationParams,
  type GenerationPreset,
  loadConversationComposerState,
  loadGlobalComposerLocalPref,
  loadNotebookSourcesLocalPref,
  saveConversationComposerState,
  saveGlobalComposerLocalPref,
  saveNotebookSourcesLocalPref,
  updateGlobalComposerDefaults,
  updateGlobalLearningSettings,
  updateNotebookComposerDefaults,
  updateNotebookLearningSettings,
  type GlobalLearningSettings,
} from "../settings/learningPersonalizationApi"
import {
  fetchProvidersOverview,
  isProviderChatModel,
  isSubscriptionOrCliProvider,
  PROVIDER_HUB_CHANGED_EVENT,
  VENDOR_DISPLAY_LABELS,
  type ProviderConfig,
} from "../settings/providerHubApi"
import {
  listSkills,
  SKILLS_CHANGED_EVENT,
  type SkillItem,
} from "../settings/skillsApi"
import { SafeMarkdownContent, SafePlainMathContent } from "./SafeMarkdownContent"
import { loadDraftRecipient, saveDraftRecipient, useConversationDraft, useDraftAttachments } from "./useConversationDraft"
import {
  extractOfflineLiteralExcerpt,
  isAbortLike,
  parseHistoryMessageContent,
  partitionOfflineAnswerParts,
  shouldRenderOfflineExcerptAsMarkdown,
  TurnTransportError,
  type IndexedAnswerPart,
} from "./turnStream"
import type {
  AnswerContentV2,
  AnswerOrigin,
  ChatAttachmentMeta,
  CitationSnapshot,
  ContextUsageResponse,
  Conversation,
  ConversationThreadViewProps,
  HistoryMessage,
  LearningAidKind,
  LearningAidRequest,
  MessageVersionSnapshot,
  ModelCatalogResponse,
  ProviderName,
  RegenerateStyle,
  RegenerateTurnInput,
  RetrievalStrategy,
  TurnInput,
  TurnIntent,
  TurnMode,
  TurnStatusStage,
} from "./types"
import { AnswerCitations, CitationMarkers } from "./AnswerCitations"
import { AnswerRegenerateMenu, AnswerVersionSwitcher } from "./AnswerVersionControls"
import { V4MessageView } from "./v4/V4MessageView"
import type { AnswerContentV4 } from "./types"
import type { V4MessagePart } from "./v4/types"
import "./journal.css"
import "./rich/rich.css"

interface SaveToNotePayload {
  markdown: string
  title: string
  userQuestion?: string | null
  attachments?: readonly ChatAttachmentMeta[]
  webMessageId?: string
  citations?: readonly CitationSnapshot[]
  turns?: readonly SaveToNoteTurnItem[]
}

/**
 * Convert an AnswerContentV4 into clean readable Markdown for Notes:
 * keeps prose, formulas, mermaid/svg/chart blocks verbatim while distilling
 * interactive `spec` cards (Quiz, BoundaryCard, StepScaffold, Flashcards, Callout, Accordion)
 * into clean Markdown sections instead of dumping raw JSON.
 */
function serializeV4AnswerForNote(
  answer: AnswerContentV4,
  parts: readonly V4MessagePart[],
): string {
  // Preserve full rich Markdown (prose, LaTeX, fenced mermaid/chart/echarts/svg/spec/widget)
  // verbatim so NotesPanel, MarkdownViewer & SplitReadOnlyNoteView render every diagram & card cleanly.
  const raw = String(answer.raw_text || "").trim()
  if (raw) return raw
  if (!parts || parts.length === 0) return ""
  const blocks: string[] = []
  for (const part of parts) {
    if (part.kind === "markdown" && part.content) {
      blocks.push(part.content.trim())
    } else if (part.kind === "spec" && part.raw) {
      blocks.push(`\`\`\`spec\n${part.raw.trim()}\n\`\`\``)
    } else if (part.kind === "widget") {
      const metaJson = JSON.stringify(part.meta || {})
      const body = [
        part.style ? `<style>\n${part.style}\n</style>` : "",
        part.html || "",
        part.script ? `<script>\n${part.script}\n</script>` : "",
      ]
        .filter(Boolean)
        .join("\n")
      blocks.push(`\`\`\`widget\n<!-- meta ${metaJson} -->\n${body}\n\`\`\``)
    }
  }
  return blocks.filter(Boolean).join("\n\n").trim()
}

interface V4HistoryMessageCardProps {
  messageId: string
  notebookId: string
  conversationId: string
  conversationTitle: string
  createdAt: string
  answer: AnswerContentV4
  parts: readonly V4MessagePart[]
  initialUiState: Record<string, unknown> | null
  versions?: readonly MessageVersionSnapshot[]
  activeVersionIndex?: number
  switchingVersion?: boolean
  pairedUserQuestion: string
  pairedUserMessageId?: string | null
  pairedUserAttachments?: readonly ChatAttachmentMeta[]
  isRunningTurn: boolean
  isTurnCancelling: boolean
  showInlineCitations: boolean
  copiedMsgId: string | null
  branchingMsgId: string | null
  unavailableCitationKeys?: ReadonlySet<string>
  hasBranchHandler: boolean
  onToggleInlineCitations: (messageId: string) => void
  onUiStateChange: (
    nbId: string,
    convId: string,
    messageId: string,
    nextState: Record<string, unknown>,
  ) => void
  onOpenCitation?: (snapshot: CitationSnapshot, matchTerms?: readonly string[]) => void
  onAskFollowUp: (prompt: string) => void
  onRetryTruncated: (question: string) => void
  onRegenerate: (messageId: string, style: RegenerateStyle) => void
  onSwitchVersion: (messageId: string, nextIndex: number) => void
  onSubmitClarify: (prompt: string) => void
  onPinRetry: (question: string, sourceId: string, filename: string) => void
  onCopyRaw: (messageId: string, rawText: string) => void
  onSaveToNote: (payload: SaveToNotePayload) => void
  onSaveFlashcard: (messageId: string, rawText: string, title: string) => void
  onSaveMistake?: (userMessageId: string, assistantMessageId: string) => void
  onBranchReply: (messageId: string) => void
}

const V4HistoryMessageCard = memo(function V4HistoryMessageCard({
  messageId,
  notebookId,
  conversationId,
  conversationTitle,
  createdAt,
  answer,
  parts,
  initialUiState,
  versions,
  activeVersionIndex = 0,
  switchingVersion = false,
  pairedUserQuestion,
  pairedUserMessageId,
  pairedUserAttachments = [],
  isRunningTurn,
  isTurnCancelling,
  showInlineCitations,
  copiedMsgId,
  branchingMsgId,
  unavailableCitationKeys,
  hasBranchHandler,
  onToggleInlineCitations,
  onUiStateChange,
  onOpenCitation,
  onAskFollowUp,
  onRetryTruncated,
  onRegenerate,
  onSwitchVersion,
  onSubmitClarify,
  onPinRetry,
  onCopyRaw,
  onSaveToNote,
  onSaveFlashcard,
  onSaveMistake,
  onBranchReply,
}: V4HistoryMessageCardProps) {
  const answerRef = useRef<HTMLDivElement>(null)
  const moreBtnRef = useRef<HTMLButtonElement>(null)
  const restoreMoreFocusRef = useRef(false)
  const [expanded, setExpanded] = useState(false)
  const [expandError, setExpandError] = useState(false)
  const [moreOpen, setMoreOpen] = useState(false)
  const dismissMoreMenu = useCallback(() => {
    restoreMoreFocusRef.current = true
    setMoreOpen(false)
  }, [])
  useEffect(() => {
    if (!moreOpen && restoreMoreFocusRef.current) {
      restoreMoreFocusRef.current = false
      moreBtnRef.current?.focus()
    }
  }, [moreOpen])
  useEffect(() => {
    if (!expanded) return
    const sync = () => setExpanded(document.fullscreenElement === answerRef.current)
    document.addEventListener("fullscreenchange", sync)
    return () => document.removeEventListener("fullscreenchange", sync)
  }, [expanded])

  const citationsById = useMemo(
    () => new Map<string, CitationSnapshot>(answer.citations.map((c) => [c.citation_id, c])),
    [answer.citations],
  )

  const canPinRetry =
    Boolean(pairedUserQuestion.trim()) &&
    !isRunningTurn &&
    !isTurnCancelling &&
    answer.mode !== "free"

  const handlePinRetry = useCallback(
    (sourceId: string, filename: string) => {
      if (!canPinRetry) return
      onPinRetry(pairedUserQuestion, sourceId, filename)
    },
    [canPinRetry, onPinRetry, pairedUserQuestion],
  )

  const handleUiState = useCallback(
    (nextState: Record<string, unknown>) => {
      onUiStateChange(notebookId, conversationId, messageId, nextState)
    },
    [conversationId, messageId, notebookId, onUiStateChange],
  )

  const handleSelectClarify = useCallback(
    (clarify: { optionId?: string; label: string; prompt: string }) => {
      const text = clarify.prompt.trim()
      if (!text) return
      onSubmitClarify(text)
    },
    [onSubmitClarify],
  )

  const matchTerms = useMemo(
    () => answer.citations.length ? evidenceTerms(pairedUserQuestion) : undefined,
    [answer.citations.length, pairedUserQuestion],
  )

  const handleOpenInlineCitation = useCallback(
    (snapshot: CitationSnapshot) => onOpenCitation?.(snapshot, matchTerms),
    [matchTerms, onOpenCitation],
  )

  const handleToggleInline = useCallback(() => {
    onToggleInlineCitations(messageId)
  }, [messageId, onToggleInlineCitations])

  const intentLabel =
    answer.turn_intent &&
    answer.turn_intent !== "auto" &&
    answer.turn_intent !== "general"
      ? TURN_INTENT_OPTIONS.find((item) => item.id === answer.turn_intent)?.shortLabel ??
        answer.turn_intent
      : null

  return (
    <div ref={answerRef} className="sn-journal-answer-v4" onClickCapture={event => {
      if (expanded && (event.target as HTMLElement).closest(".sn-v4-footer-actions, .sn-citation-marker, .sn-answer-citations button")) {
        void document.exitFullscreen()
      }
    }}>
      <header className="sn-answer-heading">
        <ProviderBrandIcon presetId={answer.provider === "responses" ? "codex_siwc" : undefined} modelId={answer.model} size={21}/>
        <strong data-msg-model={answer.model || undefined}>{answer.model || getProviderLabel(answer.provider)}</strong>
        <details>
          <summary>{answer.citations.length
            ? `已参考 ${new Set(answer.citations.map(c => c.source_id)).size} 份资料`
            : getTurnModeLabel(answer.mode)} <IconChevronDown size={12}/></summary>
          <div className="sn-v4-footer-meta">
            {getProviderLabel(answer.provider)}
            {answer.reasoning_effort && (
              <span data-msg-effort={answer.reasoning_effort}>
                · {formatReasoningEffortLabel(answer.reasoning_effort)}
              </span>
            )}
            {intentLabel && (
              <span data-msg-intent={answer.turn_intent ?? undefined}>· {intentLabel}</span>
            )}
            {answer.retrieval_mode && (
              <span
                className="sn-v4-footer-meta-subtle"
                data-msg-retrieval={answer.retrieval_mode}
              >
                ·{" "}
                {answer.retrieval_mode === "direct_read"
                  ? "全文直读"
                  : answer.retrieval_mode === "pageindex"
                    ? "目录树精读"
                    : "混合检索"}
              </span>
            )}
            <span className="sn-mono">· {formatTimestamp(createdAt)}</span>
          </div>
        </details>
        {document.fullscreenEnabled && <button type="button" className="sn-icon-btn"
          title={expanded ? "退出全屏" : "全屏阅读回答"} onClick={async () => {
            try {
              setExpandError(false)
              if (expanded) await document.exitFullscreen()
              else if (answerRef.current) { await answerRef.current.requestFullscreen(); setExpanded(true) }
            } catch { setExpandError(true) }
          }}><Maximize2 size={15}/></button>}
      </header>
      {expandError && <p role="status">无法进入全屏，请使用工作区的专注阅读。</p>}
      {(answer.failover_notice || answer.vision_relay_notice || answer.truncated) && (
        <div className="sn-v4-turn-notices">
          {answer.failover_notice && (
            <div className="sn-v4-turn-notice is-failover" role="status" data-testid="turn-failover-notice">
              <ShieldAlert size={13} aria-hidden="true" />
              <span>{answer.failover_notice}</span>
            </div>
          )}
          {answer.vision_relay_notice && (
            <div className="sn-v4-turn-notice is-vision" role="status" data-testid="turn-vision-relay-notice">
              <Eye size={13} aria-hidden="true" />
              <span>{answer.vision_relay_notice}</span>
            </div>
          )}
          {answer.truncated && (
            <div className="sn-v4-turn-notice is-failover" data-testid="turn-truncated-notice">
              <ShieldAlert size={13} aria-hidden="true" />
              <span role="alert">
                回答达到输出长度上限，已保留生成的部分。
                {pairedUserQuestion.trim() && " 重试会把原问题带回输入框。发送前可调整输出上限，核对资料与附件。"}
              </span>
              {pairedUserQuestion.trim() && (
                <button
                  type="button"
                  className="sn-journal-btn sn-v4-truncation-retry"
                  disabled={isRunningTurn}
                  onClick={() => onRetryTruncated(pairedUserQuestion)}
                >
                  重试
                </button>
              )}
            </div>
          )}
        </div>
      )}
      <V4MessageView
        parts={parts}
        rawText={answer.raw_text}
        streaming={false}
        messageId={messageId}
        notebookId={notebookId}
        citations={citationsById}
        citationDisplay={showInlineCitations ? "inline" : "hidden"}
        initialUiState={initialUiState}
        onUiStateChange={handleUiState}
        onOpenCitation={onOpenCitation ? handleOpenInlineCitation : undefined}
        onAskFollowUp={onAskFollowUp}
        onSelectClarify={handleSelectClarify}
      />

      <div className="sn-v4-msg-footer">
        <AnswerCitations
          messageId={messageId}
          citations={citationsById}
          onOpenCitation={onOpenCitation}
          unavailable={unavailableCitationKeys}
          matchTerms={matchTerms}
          retrievalTrace={answer.retrieval_trace ?? null}
          unreadSources={answer.retrieval_trace?.unread_sources}
          showInlineCitations={showInlineCitations}
          onToggleInlineCitations={handleToggleInline}
          canPinRetry={canPinRetry}
          isRetrying={isRunningTurn}
          onPinRetry={handlePinRetry}
        />

        <div className="sn-v4-footer-bar">
          <div className="sn-v4-footer-left">
            <AnswerVersionSwitcher
              messageId={messageId}
              versions={versions}
              activeVersionIndex={activeVersionIndex}
              disabled={isRunningTurn}
              switching={switchingVersion}
              onSelectVersion={onSwitchVersion}
            />
          </div>
          <div className="sn-v4-footer-right">
            {copiedMsgId === `fc:${messageId}` && (
              <span className="sn-v4-footer-feedback" role="status">
                <Check size={12} aria-hidden="true" />
                已存闪卡
              </span>
            )}
            <div className="sn-v4-footer-actions" role="group" aria-label="回复操作">
              <CopyMorphButton
                className="sn-v4-ghost-action"
                label="复制"
                copiedLabel="已复制"
                copied={copiedMsgId === messageId}
                onCopy={() => onCopyRaw(messageId, answer.raw_text)}
              />
              {pairedUserQuestion.trim() && (
                <AnswerRegenerateMenu
                  messageId={messageId}
                  disabled={isRunningTurn}
                  onSelectStyle={onRegenerate}
                />
              )}
              <button
                type="button"
                className="sn-v4-ghost-action"
                aria-label="保存到笔记"
                title="保存到笔记"
                onClick={() =>
                  onSaveToNote({
                    markdown: serializeV4AnswerForNote(answer, parts),
                    title:
                      (pairedUserQuestion.trim().slice(0, 36) || conversationTitle || "课程问答摘录"),
                    userQuestion: pairedUserQuestion,
                    attachments: pairedUserAttachments,
                    citations: answer.citations,
                    webMessageId: answer.web_citations?.length ? messageId : undefined,
                  })
                }
              >
                <BookmarkPlus size={14} aria-hidden="true" />
              </button>
              {hasBranchHandler && (
                <button
                  type="button"
                  className="sn-v4-ghost-action"
                  data-testid={`branch-msg-${messageId}`}
                  aria-label={branchingMsgId === messageId ? "创建中…" : "创建分支"}
                  title={branchingMsgId === messageId ? "正在创建分支…" : "创建分支"}
                  disabled={branchingMsgId === messageId}
                  onClick={() => onBranchReply(messageId)}
                >
                  <GitBranch size={14} aria-hidden="true" />
                </button>
              )}
              <button
                ref={moreBtnRef}
                type="button"
                className="sn-v4-ghost-action"
                aria-label="更多回答操作"
                title="更多回答操作"
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(true)}
              >
                <MoreHorizontal size={15} aria-hidden="true" />
              </button>
            </div>
          </div>

          {moreOpen && (
            <ChatSheet
              dismiss={dismissMoreMenu}
              className="sn-thread-menu sn-v4-answer-menu"
              aria-label="更多回答操作"
            >
              <div className="sn-composer-popover-head">
                更多回答操作
                <button
                  type="button"
                  className="sn-icon-btn"
                  aria-label="关闭回答操作"
                  onClick={dismissMoreMenu}
                >
                  ×
                </button>
              </div>
              <button
                type="button"
                className="sn-journal-btn"
                onClick={() => {
                  dismissMoreMenu()
                  onSaveFlashcard(
                    messageId,
                    answer.raw_text,
                    conversationTitle || "课程对话核心知识点",
                  )
                }}
              >
                {copiedMsgId === `fc:${messageId}` ? (
                  <Check size={15} aria-hidden="true" />
                ) : (
                  <Layers size={15} aria-hidden="true" />
                )}
                <span>{copiedMsgId === `fc:${messageId}` ? "已存闪卡" : "存为闪卡"}</span>
              </button>
              {pairedUserMessageId && onSaveMistake && (
                <button
                  type="button"
                  className="sn-journal-btn"
                  data-testid={`save-mistake-${messageId}`}
                  onClick={() => {
                    restoreMoreFocusRef.current = false
                    setMoreOpen(false)
                    onSaveMistake(pairedUserMessageId, messageId)
                  }}
                >
                  <BookMarked size={15} aria-hidden="true" />
                  <span>收入错题本</span>
                </button>
              )}
            </ChatSheet>
          )}
        </div>
      </div>
    </div>
  )
})

interface ThreadState {
  notebookId: string
  conversationId: string
  messages: HistoryMessage[]
  loading: boolean
  error: string | null
}

interface SelectedSourceRef {
  id: string
  filename: string
  version: number
}

interface ExecuteTurnParams {
  webTarget?: string
  recipients?: TurnInput["recipients"]
  webNotice?: string
  questionText: string
  submittedDraft?: string
  turnMode: TurnMode
  turnProvider: ProviderName
  turnHubProviderId?: string | null
  sourcesSnapshot: SelectedSourceRef[]
  learningAids?: LearningAidRequest
  visualReview?: boolean
  examSelection?: ForgeTutorAttachment
  turnModel?: string | null
  turnEffort?: string | null
  turnRichReply?: boolean
  turnIntent?: TurnIntent
  visualStyle?: ComposerVisualStyle
  activeSkillIds?: string[]
  pinSourceIds?: string[]
  attachmentIds?: string[]
  generationParams?: GenerationParams
  retrievalStrategy?: RetrievalStrategy
}

interface ActiveTurnState {
  runId: string
  input: TurnInput
  retrySnapshot: ExecuteTurnParams
  sourceNames: string[]
  status: "running" | "still_running" | "error" | "cancelled"
  stageText: string
  thinkingText: string
  streamingText: string
  errorCode?: string
  errorMessage?: string
  retryable: boolean
  cancelling: boolean
  targetMessageId?: string | null
  regenerateStyle?: RegenerateStyle
}

interface TurnProvenanceMeta {
  mode: TurnMode
  sourceNames: string[]
}

const MODE_OPTIONS: readonly { id: TurnMode; label: string }[] = [
  { id: "sources_only", label: "仅限资料" },
  { id: "mixed", label: "智能混合" },
  { id: "free", label: "自由问答" },
]

type ModelCamp = "subscription_cli" | "api"

const MODEL_CAMP_OPTIONS: readonly { id: ModelCamp; label: string }[] = [
  { id: "subscription_cli", label: "订阅 / 本机 CLI" },
  { id: "api", label: "API 服务" },
]

const RETRIEVAL_STRATEGY_OPTIONS: readonly { id: RetrievalStrategy; label: string }[] = [
  { id: "auto", label: "跟随设置" },
  { id: "hybrid", label: "混合检索" },
  { id: "pageindex", label: "目录树精读" },
]

const TURN_INTENT_OPTIONS: readonly {
  id: TurnIntent
  label: string
  shortLabel: string
  hint: string
}[] = [
  { id: "auto", label: "日常问答", shortLabel: "日常问答", hint: "按当前个性化自然讲解" },
  { id: "diagnose", label: "帮我查错", shortLabel: "帮我查错", hint: "先核对题干/步骤再定位断点" },
  { id: "scaffold", label: "一步步引导", shortLabel: "分步引导", hint: "分步脚手架启发，不剧透" },
  { id: "cram", label: "考前速通", shortLabel: "考前速通", hint: "直击结论、口诀与失分边界" },
]

const SOURCE_REQUIRED = Symbol("source-required")

type ComposerVisualStyle = "text_first" | "auto" | "proactive"

const VISUAL_STYLE_OPTIONS: readonly {
  id: ComposerVisualStyle
  label: string
  hint: string
}[] = [
  { id: "text_first", label: "纯文极速", hint: "少画图、快响应" },
  { id: "auto", label: "智能配图", hint: "按题自动配图" },
  { id: "proactive", label: "深度图解", hint: "积极配图与交互" },
]

const VISUAL_TOOL_CARDS: readonly {
  kind: LearningAidKind
  label: string
  shortLabel: string
  hint: string
}[] = [
  { kind: "diagram", label: "结构 / 流程图", shortLabel: "结构图", hint: "ER 图、流程图、全屏灯箱" },
  { kind: "chart", label: "函数 / 曲线图", shortLabel: "曲线图", hint: "多曲线对比、极值与数据图" },
  { kind: "interactive", label: "交互实验室", shortLabel: "交互模拟", hint: "滑块拖动、参数实时联动" },
  { kind: "quiz", label: "随堂自测", shortLabel: "随堂自测", hint: "即时作答与自动判分解析" },
  { kind: "flashcards", label: "记忆闪卡", shortLabel: "记忆闪卡", hint: "可翻转核心要点背诵卡" },
  { kind: "scaffold_card", label: "分步 / 避坑卡", shortLabel: "分步避坑", hint: "思考脚手架与易错边界清单" },
]

function stageToLabel(stage: TurnStatusStage, visualReview = false): string {
  switch (stage) {
    case "retrieving":
      return visualReview ? "正在检索并核验相关图像…" : "正在检索课程资料…"
    case "answering":
      return visualReview ? "正在进行视觉复核并生成回答…" : "正在生成回答…"
    case "saving":
      return "正在保存回答…"
  }
}

const NON_RETRYABLE_VISUAL_ERROR_CODES = new Set([
  "visual_review_unavailable",
  "visual_review_no_image",
  "visual_review_budget_exceeded",
  "asset_mismatch",
  "model_selection_invalid",
])

function serializeV2ToMarkdown(answer: AnswerContentV2): string {
  const sections: string[] = []
  for (const part of answer.parts) {
    const literal =
      answer.provider === "offline" && part.origin === "course"
        ? extractOfflineLiteralExcerpt(part.markdown)
        : null
    sections.push((literal ?? part.markdown).trim())
  }
  if (answer.citations.length > 0) {
    const refs = answer.citations.map(
      (c) => `- [${c.citation_id}] ${c.filename}（${formatCitationLocator(c.locator)}）`,
    )
    sections.push(`#### 参考出处\n${refs.join("\n")}`)
  }
  return sections.filter(Boolean).join("\n\n")
}

function originToLabel(
  origin: AnswerOrigin,
  options?: { isOfflineLiteralEvidence?: boolean },
): string {
  switch (origin) {
    case "course":
      return options?.isOfflineLiteralEvidence ? "课程依据 · 原文摘录" : "课程依据"
    case "general":
      return "模型常识"
    case "demo":
      return "演示说明"
    case "insufficient":
      return "依据不足"
  }
}

function formatTurnError(code: string | undefined, message: string): string {
  if (code === "retrieval_budget_exceeded") {
    return `${message}（请减少所选资料数量后重新提问。）`
  }
  if (code === "invalid_provider_answer") {
    return `输出校验未通过：${message}`
  }
  return message
}

function createInitialThreadState(
  notebookId: string,
  conversationId: string,
): ThreadState {
  return {
    notebookId,
    conversationId,
    messages: [],
    loading: Boolean(notebookId && conversationId),
    error: null,
  }
}

const COMPOSER_LOADING = "正在读取可用模型配置，请稍候片刻再点击发送。"
const DEFAULT_UNTITLED_CONVERSATION = "新会话"
const AUTO_TITLE_MAX_CHARS = 22

function deriveAutoConversationTitle(question: string): string {
  const compact = question
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/^>+\s*/gm, "")
    .replace(/[#*_`~[\]()]/g, " ")
    .replace(/\s+/g, " ")
    .trim()
  if (!compact) return DEFAULT_UNTITLED_CONVERSATION
  const chars = Array.from(compact)
  if (chars.length <= AUTO_TITLE_MAX_CHARS) return compact
  return `${chars.slice(0, AUTO_TITLE_MAX_CHARS).join("").trimEnd()}…`
}

export function ConversationThreadView({
  navigation,
  notebookId,
  conversationId,
  conversationTitle,
  updatedAt,
  onOpenHub,
  onConversationRenamed,
  onOpenCitation,
  onConversationUpdated,
  onActiveTurnPromoted,
  onBranchFromMessage,
  onConversationStreamingChange,
  unavailableCitationKeys,
}: ConversationThreadViewProps) {
  const [state, setState] = useState<ThreadState>(() =>
    createInitialThreadState(notebookId, conversationId),
  )
  const [attempt, setAttempt] = useState(0)

  const [courseSources, setCourseSources] = useState<SourceItem[]>(
    () => getCachedSources(notebookId) ?? [],
  )
  const [courseFolders, setCourseFolders] = useState<SourceFolder[]>(
    () => getCachedSourceFolders(notebookId) ?? [],
  )
  const [loadingSources, setLoadingSources] = useState(
    () => Boolean(notebookId) && !getCachedSources(notebookId),
  )

  const [savedRecipient] = useState(() => loadDraftRecipient(notebookId, conversationId))
  const [savedComposer] = useState(() => loadConversationComposerState(conversationId))
  const syncModels = remote ? supports("desktop_preferences") : typeof window !== "undefined" && "__examNotebookDesktop" in window
  const [globalPref] = useState(() => loadGlobalComposerLocalPref())
  const [nbPref] = useState(() => loadNotebookSourcesLocalPref(notebookId))
  const [pendingSelection, setPendingSelection] = useState<string[] | "all" | null>(null)
  const [composerHydrated, setComposerHydrated] = useState(false)
  const userTouchedModeRef = useRef(false)
  const userTouchedProviderRef = useRef<boolean>(false)
  const userTouchedModelRef = useRef<boolean>(false)
  const userTouchedSourcesRef = useRef<boolean>(false)
  const autoFollowReadyRef = useRef<boolean>(false)
  const notebookSelectionCustomizedRef = useRef<boolean>(false)

  const [mode, setMode] = useState<TurnMode>(
    savedComposer?.mode ?? nbPref?.mode ?? "sources_only",
  )
  const [explicitSubscription, setExplicitSubscription] = useState(globalPref?.provider === "responses")
  const [preferredProvider, setPreferredProvider] = useState<ProviderName>(() => {
    const candidate = savedRecipient?.provider ?? savedComposer?.provider ?? globalPref?.provider
    return candidate === "hub" || candidate === "responses" ? candidate : "responses"
  })
  const [searchConfig, setSearchConfig] = useState<SearchConfig>()
  const [webConsent, setWebConsent] = useState<WebConsent | null>(null)
  const [hubProviders, setHubProviders] = useState<ProviderConfig[]>([])
  const [hubChatSlotProviderId, setHubChatSlotProviderId] = useState<string | null>(null)
  const [hubChatSlotModelId, setHubChatSlotModelId] = useState<string | null>(null)
  const [orphanedChatSlot, setOrphanedChatSlot] = useState(false)
  const [subscriptionSlot, setSubscriptionSlot] = useState<string | null>(null)
  const [hubLoadFailed, setHubLoadFailed] = useState(false)
  const [loadingProviders, setLoadingProviders] = useState(true)
  const [threadActions, setThreadActions] = useState(false)
  const [hubModelSearch, setHubModelSearch] = useState("")
  const [pickerCampOverride, setPickerCampOverride] = useState<ModelCamp | null>(null)
  const lastSubSelectionRef = useRef<
    { kind: "responses" } | { kind: "hub"; providerId: string } | null
  >(null)
  const lastApiProviderIdRef = useRef<string | null>(null)
  const [selectedHubProviderId, setSelectedHubProviderId] = useState<string | null>(
    savedRecipient?.provider === "hub" ? savedRecipient.providerId : savedComposer?.providerId ?? globalPref?.providerId ?? null,
  )
  const hubAvailable = hubProviders.length > 0
  const [draftChannel, setDraftChannel] = useState(savedRecipient?.provider)
  const [draftRevision, setDraftRevision] = useState(savedRecipient?.provider === "hub" ? savedRecipient.revision : undefined)
  const [unconfirmedDraft, setUnconfirmedDraft] = useState(
    savedRecipient?.provider === "responses" ? !savedRecipient.model : Boolean(savedRecipient && !savedRecipient.revision),
  )
  const [responsesAvailable, setResponsesAvailable] = useState(false)
  const hasLiveProvider = hubAvailable || responsesAvailable
  const provider: ProviderName = draftChannel ?? (
    preferredProvider === "responses" && explicitSubscription ? "responses" :
    preferredProvider === "hub" && selectedHubProviderId ? "hub" :
    subscriptionSlot !== null ? "responses" :
    orphanedChatSlot || hubChatSlotProviderId || (preferredProvider === "hub" && hubAvailable) ? "hub" :
    responsesAvailable || !hubAvailable ? "responses" : "hub"
  )
  const [retrievalStrategy, setRetrievalStrategy] = useState<RetrievalStrategy>("auto")
  const [quickUploadStatus, setQuickUploadStatus] = useState<string | null>(null)
  const [composing, setComposing] = useState(false)
  const ghostId = useId()
  const [isDragOverComposer, setIsDragOverComposer] = useState(false)
  const [scrolledUp, setScrolledUp] = useState(false)
  const sendIconRef = useRef<HTMLSpanElement>(null)
  const quickUploadInputRef = useRef<HTMLInputElement>(null)
  // Persisted message bodies are immutable JSON. Reuse parsing across stream chunks,
  // let old bodies be collected and isolate the cache per conversation.
  const parseStored=useMemo(()=>{
    const parsed=new WeakMap<object,ReturnType<typeof parseHistoryMessageContent>>()
    return (body:unknown)=>{
      if(!body || typeof body!=="object")return parseHistoryMessageContent(body)
      const cached=parsed.get(body)
      if(cached)return cached
      const value=parseHistoryMessageContent(body)
      parsed.set(body,value)
      return value
    }
  },[notebookId,conversationId])
  const [photos,setPhotos]=useState<File[]|null>(null)
  useEffect(()=>{setPhotos(null);setAttachMenu(false)},[conversationId,notebookId])
  const [attachMenu, setAttachMenu] = useState<DOMRect|false>(false)
  const chatAttachInputRef = useRef<HTMLInputElement>(null)
  const attachmentDraft = useDraftAttachments(notebookId, conversationId)
  const { items: pendingAttachments, changeItems, setItems: setPendingAttachments, recovery } = attachmentDraft
  const attachmentOp = useRef<symbol | null>(null)
  const [uploadingAttachments, setUploadingAttachments] = useState(false)
  const [removingId, setRemovingId] = useState<string | null>(null)
  const [failedRemoval, setFailedRemoval] = useState<string | null>(null)
  const attachmentsBusy = uploadingAttachments || Boolean(removingId)
  const sendBlockedByAttachments = attachmentsBusy || Boolean(failedRemoval) || recovery !== "ready"
  const [savingAttIds, setSavingAttIds] = useState<Set<string>>(() => new Set())
  const [zoomedImage, setZoomedImage] = useState<{ url: string; filename: string } | null>(null)
  const [mistakeModalTarget, setMistakeModalTarget] = useState<{
    userMessageId: string
    assistantMessageId: string
  } | null>(null)
  const [turnGenParams, setTurnGenParams] = useState<GenerationParams>(DEFAULT_GENERATION_PARAMS)
  const [attachmentRecipients, setAttachmentRecipients] = useState<KnowledgeProviderCapability | null>(null)
  const [visualConsent, setVisualConsent] = useState<string | null>(null)
  const [modelCatalog, setModelCatalog] = useState<ModelCatalogResponse | null>(null)
  const [loadingCatalog, setLoadingCatalog] = useState(false)
  const [convDefaultModel, setConvDefaultModel] = useState<string | null>(null)
  const [convDefaultEffort, setConvDefaultEffort] = useState<string | null>(null)
  const [selectedModel, setSelectedModel] = useState<string | null>(
    savedRecipient?.model ?? savedComposer?.model ?? globalPref?.model ?? null,
  )
  const [selectedEffort, setSelectedEffort] = useState<string | null>(
    savedComposer?.reasoningEffort ?? globalPref?.reasoningEffort ?? null,
  )
  const [savingModelDefault, setSavingModelDefault] = useState(false)
  const [contextUsage, setContextUsage] = useState<ContextUsageResponse | null>(null)
  const [savingContextSettings, setSavingContextSettings] = useState(false)
  const [contextSettingsError, setContextSettingsError] = useState<string | null>(null)
  const compactRequest = useRef(0)
  const contextRead = useRef(0)
  const [compacting, setCompacting] = useState(false)
  const [compactNotice, setCompactNotice] = useState<string | null>(null)
  const [saveNoteDraft, setSaveNoteDraft] = useState<SaveToNotePayload | null>(null)
  const [selectMode, setSelectMode] = useState(false)
  const [selectedTurnIds, setSelectedTurnIds] = useState<Set<string>>(() => new Set())
  const [exportDialogOpen, setExportDialogOpen] = useState(false)
  const [exportInitialIds, setExportInitialIds] = useState<string[] | undefined>(undefined)
  const [selectedQuote, setSelectedQuote] = useState<{
    fullText: string
    preview: string
  } | null>(null)
  const [quoteCopyState, setQuoteCopyState] = useState<"idle" | "copied" | "failed">("idle")
  const quoteCopyTimerRef = useRef<number | null>(null)
  const messagesListRef = useRef<HTMLOListElement | null>(null)
  const [copiedMsgId, setCopiedMsgId] = useState<string | null>(null)
  const [editingTitle, setEditingTitle] = useState(false)
  const [titleDraft, setTitleDraft] = useState(conversationTitle)
  const [savingTitle, setSavingTitle] = useState(false)
  const [localTitle, setLocalTitle] = useState(conversationTitle)
  const titleInputRef = useRef<HTMLInputElement>(null)
  const onConversationRenamedRef = useRef(onConversationRenamed)
  onConversationRenamedRef.current = onConversationRenamed

  useEffect(() => {
    setLocalTitle(conversationTitle)
  }, [conversationTitle])

  useEffect(() => {
    setTitleDraft(conversationTitle)
    setEditingTitle(false)
    setSavingTitle(false)
    setSelectMode(false)
    setSelectedTurnIds(new Set())
    setExportDialogOpen(false)
    setZoomedImage(null)
  }, [conversationId])

  const commitInlineTitleRename = useCallback(async () => {
    if (savingTitle) return
    const cleaned = titleDraft.trim()
    setEditingTitle(false)
    if (!cleaned || cleaned === localTitle) {
      setTitleDraft(localTitle)
      return
    }
    setSavingTitle(true)
    try {
      const updated: Conversation = await updateConversation(
        notebookId,
        conversationId,
        { title: cleaned },
      )
      setLocalTitle(updated.title)
      setTitleDraft(updated.title)
      onConversationRenamedRef.current?.(updated)
      onConversationUpdatedRef.current?.()
    } catch (err) {
      setTitleDraft(localTitle)
      setComposerError(formatErrorMessage(err, "重命名会话失败，请重试。"))
    } finally {
      setSavingTitle(false)
    }
  }, [conversationId, localTitle, notebookId, savingTitle, titleDraft])
  const [selectedSources, setSelectedSources] = useState<SelectedSourceRef[]>(
    [],
  )
  const [openMenu, setOpenMenu] = useState<
    "sources" | "tools" | "model" | "context" | "web" | null
  >(null)
  const [turnIntent, setTurnIntent] = useState<TurnIntent>("auto")
  const [visualStyleOverride, setVisualStyleOverride] = useState<ComposerVisualStyle>("auto")
  const [availableExtraSkills, setAvailableExtraSkills] = useState<SkillItem[]>([])
  const [turnExtraSkillIds, setTurnExtraSkillIds] = useState<string[]>([])

  useEffect(() => {
    const controller = new AbortController()
    const load = () => {
      listSkills(controller.signal)
        .then((items) => {
          if (controller.signal.aborted) return
          setAvailableExtraSkills(
            items.filter(
              (s) =>
                s.category !== "discipline" &&
                s.id !== "builtin:task-workbench-core" &&
                s.scopes.includes("chat"),
            ),
          )
        })
        .catch(() => {})
    }
    load()
    const onChanged = () => load()
    window.addEventListener(SKILLS_CHANGED_EVENT, onChanged)
    return () => {
      controller.abort()
      window.removeEventListener(SKILLS_CHANGED_EVENT, onChanged)
    }
  }, [])
  const [retrievalExpanded, setRetrievalExpanded] = useState(false)
  const [branchingMsgId, setBranchingMsgId] = useState<string | null>(null)
  const [switchingVersionMsgId, setSwitchingVersionMsgId] = useState<string | null>(null)
  const [manualAidTriggers, setManualAidTriggers] = useState<
    ReadonlySet<LearningAidKind>
  >(() => new Set())
  const [selectionNotice, setSelectionNotice] = useState<string | null>(null)
  const [questionInput, setQuestionInput] = useConversationDraft(notebookId, conversationId)
  const [examDraft, setExamDraft] = useState<{ scope: string; value: ForgeTutorAttachment } | null>(null)
  const examScope = `${notebookId}:${conversationId}`
  const examSelection = examDraft?.scope === examScope ? examDraft.value : undefined
  const [followupSuggestionEnabled, setFollowupSuggestionEnabled] = useState(true)
  const [dismissedFollowupId, setDismissedFollowupId] = useState<string | null>(null)
  const [composerError, setComposerError] = useState<string | typeof SOURCE_REQUIRED | null>(null)
  const composerLoading = loadingProviders || !composerHydrated
  useEffect(() => {
    if (!composerLoading) {
      setComposerError(message => message === COMPOSER_LOADING ? null : message)
    }
  }, [composerLoading])
  const [activeTurn, setActiveTurn] = useState<ActiveTurnState | null>(null)
  const [expandedMoreEvidence, setExpandedMoreEvidence] = useState<
    ReadonlySet<string>
  >(() => new Set())
  const [rawExcerptKeys, setRawExcerptKeys] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const [inlineCitationMsgIds, setInlineCitationMsgIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  )
  const [provenanceByMsgId, setProvenanceByMsgId] = useState<
    Record<string, TurnProvenanceMeta>
  >({})

  const pickerId = useId()
  const toolsMenuId = useId()
  const modelMenuId = useId()
  const composerRef = useRef<HTMLFormElement>(null)
  const activeScopeRef = useRef<{
    notebookId: string
    conversationId: string
    activeRunId: string | null
  }>({
    notebookId,
    conversationId,
    activeRunId: null,
  })
  const turnAbortRef = useRef<AbortController | null>(null)
  const pendingStreamDeltaRef = useRef("")
  const pendingThinkingDeltaRef = useRef("")
  const streamRafRef = useRef<number | null>(null)
  const cancelPendingStreamFlush = useCallback(() => {
    if (streamRafRef.current !== null) {
      if (typeof window !== "undefined" && typeof window.cancelAnimationFrame === "function") {
        window.cancelAnimationFrame(streamRafRef.current)
      }
      streamRafRef.current = null
    }
    pendingStreamDeltaRef.current = ""
    pendingThinkingDeltaRef.current = ""
  }, [])
  const onConversationUpdatedRef = useRef(onConversationUpdated)
  onConversationUpdatedRef.current = onConversationUpdated
  const messagesScrollRef = useRef<HTMLDivElement>(null)
  const followingMessagesRef = useRef(true)
  const autoScrollUntilRef = useRef(0)
  const prevScrollTopRef = useRef(0)
  const composerInputRef = useRef<HTMLTextAreaElement>(null)
  const [uiWrites,setUiWrites]=useState(0)
  const uiStateTimersRef = useRef<Map<string, number>>(new Map())

  useEffect(() => {
    const timers = uiStateTimersRef.current
    return () => {
      cancelPendingStreamFlush()
      for (const timerId of timers.values()) {
        window.clearTimeout(timerId)
      }
      timers.clear()
    }
  }, [cancelPendingStreamFlush])

  const handleSubmitQuestionRef = useRef<
    (
      event?: React.FormEvent<HTMLFormElement>,
      overrideQuestion?: string,
      extra?: { pinSourceIds?: string[]; extraSources?: SelectedSourceRef[] },
    ) => void
  >(() => {})
  const handleInsertFollowUpRef = useRef<(prefill: string) => void>(() => {})
  const isRunningTurnRef = useRef(false)
  const handleBranchReplyRef = useRef<(messageId: string) => Promise<void>>(async () => {})
  const executeRegenerateRef = useRef<(messageId: string, style: RegenerateStyle) => void>(() => {})

  const handleRegenerateMessage = useCallback((messageId: string, style: RegenerateStyle) => {
    executeRegenerateRef.current(messageId, style)
  }, [])

  const handleSwitchMessageVersion = useCallback(
    (messageId: string, nextIndex: number) => {
      if (!notebookId || !conversationId || isRunningTurnRef.current) return
      const targetNb = notebookId
      const targetConv = conversationId
      let previousSnapshot: HistoryMessage | null = null
      let targetVersion: MessageVersionSnapshot | null = null

      setState((prev) => {
        if (prev.notebookId !== targetNb || prev.conversationId !== targetConv) return prev
        const existing = prev.messages.find((m) => m.id === messageId)
        if (!existing || !existing.versions || !existing.versions[nextIndex]) return prev
        previousSnapshot = existing
        targetVersion = existing.versions[nextIndex]
        const nextMessages = prev.messages.map((m) =>
          m.id === messageId && targetVersion
            ? {
                ...m,
                content_json: targetVersion.content_json,
                ui_state_json: targetVersion.ui_state_json ?? null,
                active_version_index: nextIndex,
              }
            : m,
        )
        return { ...prev, messages: nextMessages }
      })

      if (!targetVersion) return
      setSwitchingVersionMsgId(messageId)
      void switchMessageActiveVersion(targetNb, targetConv, messageId, nextIndex)
        .then((updated) => {
          setState((prev) => {
            if (prev.notebookId !== targetNb || prev.conversationId !== targetConv) return prev
            return {
              ...prev,
              messages: mergeHistoryMessages(prev.messages, [updated], targetConv),
            }
          })
        })
        .catch((error: unknown) => {
          if (previousSnapshot) {
            const rollback = previousSnapshot
            setState((prev) => {
              if (prev.notebookId !== targetNb || prev.conversationId !== targetConv) return prev
              return {
                ...prev,
                messages: mergeHistoryMessages(prev.messages, [rollback], targetConv),
              }
            })
          }
          setComposerError(formatErrorMessage(error, "切换回答版本失败，请重试。"))
        })
        .finally(() => {
          setSwitchingVersionMsgId((curr) => (curr === messageId ? null : curr))
        })
    },
    [conversationId, notebookId],
  )

  const handleV4PinRetry = useCallback(
    (question: string, sourceId: string, filename: string) => {
      handleSubmitQuestionRef.current(undefined, question, {
        pinSourceIds: [sourceId],
        extraSources: [{ id: sourceId, filename, version: 1 }],
      })
    },
    [],
  )

  const handleV4AskFollowUp = useCallback((prompt: string) => {
    handleInsertFollowUpRef.current(prompt)
  }, [])

  const handleV4RetryTruncated = useCallback((question: string) => {
    if (isRunningTurnRef.current) return
    if (questionInput.trim() || pendingAttachments.length > 0 || examSelection) {
      setComposerError("输入框已有草稿或附件，请先处理后再重试。")
      composerInputRef.current?.focus()
      return
    }
    setComposerError(null)
    setSelectedQuote(null)
    setQuestionInput(question)
    composerInputRef.current?.focus()
  }, [examSelection, pendingAttachments.length, questionInput, setQuestionInput])

  const handleV4SubmitClarify = useCallback((prompt: string) => {
    if (!isRunningTurnRef.current) {
      handleSubmitQuestionRef.current(undefined, prompt)
    } else {
      handleInsertFollowUpRef.current(prompt)
    }
  }, [])

  const handleV4BranchReply = useCallback((messageId: string) => {
    void handleBranchReplyRef.current(messageId)
  }, [])

  const handleToggleInlineCitations = useCallback((messageId: string) => {
    setInlineCitationMsgIds((prev) => {
      const next = new Set(prev)
      if (next.has(messageId)) next.delete(messageId)
      else next.add(messageId)
      return next
    })
  }, [])

  const handleCopyRawMessage = useCallback((messageId: string, rawText: string) => {
    void navigator.clipboard
      .writeText(rawText)
      .then(() => {
        setCopiedMsgId(messageId)
        window.setTimeout(() => setCopiedMsgId(null), 1800)
      })
      .catch(() => {})
  }, [])

  const handleOpenSaveToNote = useCallback((payload: SaveToNotePayload) => {
    setSaveNoteDraft(payload)
  }, [])

  const handleSaveRawFlashcard = useCallback(
    (messageId: string, rawText: string, title: string) => {
      void createFlashcard(notebookId, {
        card_type: "qa",
        front: title,
        back: rawText.slice(0, 1800),
        source_citation: `会话「${localTitle || "当前对话"}」`,
      })
        .then(() => {
          setCopiedMsgId(`fc:${messageId}`)
          window.setTimeout(() => setCopiedMsgId(null), 1800)
        })
        .catch(() => {})
    },
    [localTitle, notebookId],
  )

  const handleV4UiStateChange = useCallback(
    (
      targetNbId: string,
      targetConvId: string,
      messageId: string,
      nextState: Record<string, unknown>,
    ) => {
      setState((prev) =>
        prev.notebookId === targetNbId && prev.conversationId === targetConvId
          ? {
              ...prev,
              messages: prev.messages.map((msg) =>
                msg.id === messageId ? { ...msg, ui_state_json: nextState } : msg,
              ),
            }
          : prev,
      )
      const prevTimer = uiStateTimersRef.current.get(messageId)
      if (prevTimer !== undefined) {
        window.clearTimeout(prevTimer)
      } else setUiWrites(n=>n+1)
      const nextTimer = window.setTimeout(() => {
        uiStateTimersRef.current.delete(messageId)
        void patchMessageUiState(targetNbId, targetConvId, messageId, nextState).catch(() => {})
          .finally(()=>setUiWrites(n=>n-1))
      }, 320)
      uiStateTimersRef.current.set(messageId, nextTimer)
    },
    [],
  )

  // Archive status follows the current source list, independently of indexing progress.
  const currentAttachment = useMemo(() => {
    const ids = new Set(courseSources.map((item) => item.id))
    return (att: ChatAttachmentMeta) =>
      att.saved_source_id && !loadingSources && !ids.has(att.saved_source_id)
        ? { ...att, saved_source_id: null }
        : att
  }, [courseSources, loadingSources])

  const readySources = useMemo(
    () =>
      courseSources.filter(
        (item) =>
          item.notebook_id === notebookId &&
          normalizeIndexStatus(item.index_status, item.kind, item.filename) === "ready",
      ),
    [courseSources, notebookId],
  )

  const sourceStatuses = useMemo(() => courseSources.filter(item => item.notebook_id === notebookId)
    .map(item => normalizeIndexStatus(item.index_status, item.kind, item.filename)), [courseSources, notebookId])
  const indexing = sourceStatuses.includes("indexing")
  const sourceHint = loadingSources ? "正在同步课程资料…"
    : readySources.length ? "资料已就绪，尚未勾选。"
    : indexing ? "正在建立索引，完成后即可选择资料。"
    : sourceStatuses.includes("failed") || sourceStatuses.includes("no_text")
      ? "资料解析失败或没有可读文本，请在「来源」检查文件并重新索引。"
    : sourceStatuses.includes("not_indexed") ? "资料尚未索引，请在「来源」建立索引。"
    : "暂无可检索资料，请在「来源」导入并索引资料。"

  const readySourceMap = useMemo(() => {
    const map = new Map<string, SourceItem>()
    for (const item of readySources) {
      map.set(item.id, item)
    }
    return map
  }, [readySources])

  const reconcileSelectionWithSources = useCallback(
    (items: readonly SourceItem[], targetNotebookId: string) => {
      const readyById = new Map<string, SourceItem>()
      for (const item of items) {
        if (
          item.notebook_id === targetNotebookId &&
          normalizeIndexStatus(item.index_status, item.kind, item.filename) === "ready"
        ) {
          readyById.set(item.id, item)
        }
      }
      setSelectedSources((prev) => {
        if (prev.length === 0) return prev
        const next: SelectedSourceRef[] = []
        const removedNames: string[] = []
        let changed = false
        for (const entry of prev) {
          const hit = readyById.get(entry.id)
          if (!hit || hit.version !== entry.version) {
            removedNames.push(entry.filename)
            changed = true
          } else {
            if (hit.filename !== entry.filename) {
              changed = true
            }
            next.push({
              id: hit.id,
              filename: hit.filename,
              version: hit.version,
            })
          }
        }
        if (removedNames.length > 0) {
          setVisualConsent(null)
          setSelectionNotice(
            `已移除状态或版本失效的资料：${removedNames.join("、")}。请确认来源后再提问。`,
          )
        }
        return changed ? next : prev
      })
    },
    [],
  )

  const refreshCourseSources = useCallback(
    async (targetNotebookId: string) => {
      if (!targetNotebookId) return
      const snapshotVersion = beginSourcesListFetch()
      try {
        const [fetched, fetchedFolders] = await Promise.all([
          listSources(targetNotebookId),
          listSourceFolders(targetNotebookId).catch(() => []),
        ])
        if (activeScopeRef.current.notebookId !== targetNotebookId) {
          return
        }
        const stored = setCachedSources(targetNotebookId, fetched, {
          snapshotVersion,
        })
        const storedFolders = setCachedSourceFolders(targetNotebookId, fetchedFolders)
        setCourseSources(stored)
        setCourseFolders(storedFolders)
        setLoadingSources(false)
        reconcileSelectionWithSources(stored, targetNotebookId)
      } catch {
        if (activeScopeRef.current.notebookId === targetNotebookId) {
          setLoadingSources(false)
        }
      }
    },
    [reconcileSelectionWithSources],
  )

  // The sources pane can unmount while the first upload is still indexing.
  useEffect(() => {
    if (!indexing) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number
    async function poll() {
      const snapshotVersion = beginSourcesListFetch()
      try {
        const items = await listSources(notebookId, signal)
        if (!signal.aborted) setCachedSources(notebookId, items, { snapshotVersion })
      } catch { /* Keep the current selection on transient read failures. */ }
      if (!signal.aborted) timer = window.setTimeout(poll, 2500)
    }
    timer = window.setTimeout(poll, 1500)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [indexing, notebookId])

  // Reset per-conversation ephemeral composer/turn state and abort active SSE on scope change or unmount
  useEffect(() => {
    turnAbortRef.current?.abort()
    turnAbortRef.current = null
    followingMessagesRef.current = true
    autoScrollUntilRef.current = 0
    prevScrollTopRef.current = 0
    activeScopeRef.current = {
      notebookId,
      conversationId,
      activeRunId: null,
    }
    setVisualConsent(null)
    setConvDefaultModel(null)
    setConvDefaultEffort(null)
    compactRequest.current++
    contextRead.current++
    setCompacting(false)
    setContextUsage(null)
    setCompactNotice(null)
    setSelectedQuote(null)
    setSaveNoteDraft(null)
    setOpenMenu(null)
    setManualAidTriggers(new Set())
    setSelectionNotice(null)
    setComposing(false)
    setIsDragOverComposer(false)
    setDismissedFollowupId(null)
    setComposerError(null)
    setActiveTurn(null)
    setExpandedMoreEvidence(new Set())
    setRawExcerptKeys(new Set())
    setProvenanceByMsgId({})
    setUploadingAttachments(false)
    setRemovingId(null)
    setFailedRemoval(null)
    setMistakeModalTarget(null)

    return () => {
      attachmentOp.current = null
      turnAbortRef.current?.abort()
      turnAbortRef.current = null
      activeScopeRef.current.activeRunId = null
    }
  }, [notebookId, conversationId])

  // Hydrate durable global model/provider defaults and per-course remembered source selection from SQLite
  useEffect(() => {
    if (!notebookId || !conversationId) return
    const controller = new AbortController()
    setComposerHydrated(false)
    setPendingSelection(null)
    userTouchedModeRef.current = false
    userTouchedProviderRef.current = false
    userTouchedModelRef.current = false
    userTouchedSourcesRef.current = false
    autoFollowReadyRef.current = false
    notebookSelectionCustomizedRef.current = false

    const localGlobal = loadGlobalComposerLocalPref()
    const localConv = loadConversationComposerState(conversationId)
    // The synced choice wins over an idle thread’s last selection, never its draft.
    const threadModel = syncModels && localGlobal && !savedRecipient ? null : localConv
    const localNb = loadNotebookSourcesLocalPref(notebookId)

    void Promise.all([
      fetchGlobalLearningSettings(controller.signal).catch(() => null),
      fetchNotebookComposerDefaults(notebookId, controller.signal).catch(() => null),
    ]).then(([globalSettings, nbDefaults]) => {
      if (controller.signal.aborted) return

      if (globalSettings && typeof globalSettings.followup_suggestion_enabled === "boolean") {
        setFollowupSuggestionEnabled(globalSettings.followup_suggestion_enabled)
      }
      if (globalSettings?.generation_params) {
        setTurnGenParams(globalSettings.generation_params)
      }

      const rawDesiredProvider =
        savedRecipient?.provider ??
        threadModel?.provider ??
        localGlobal?.provider ??
        nbDefaults?.provider ??
        globalSettings?.default_provider
      const desiredProvider: ProviderName =
        rawDesiredProvider === "hub" || rawDesiredProvider === "responses"
          ? rawDesiredProvider
          : "responses"
      if (!userTouchedProviderRef.current) {
        // Older threads also recorded the implicit Responses fallback without a model.
        // A saved global choice, a concrete subscription model, or a pinned draft is binding.
        setExplicitSubscription((localGlobal?.provider === "responses" && (syncModels || Boolean(localGlobal.model))) ||
          (threadModel?.provider === "responses" && Boolean(threadModel.model)))
        setPreferredProvider(desiredProvider)
        if (desiredProvider === "hub") {
          setSelectedHubProviderId(savedRecipient?.provider === "hub" ? savedRecipient.providerId :
            threadModel?.providerId || localGlobal?.providerId || globalSettings?.default_provider_id || null)
        }
      }

      if (!userTouchedModelRef.current) {
        const restoredModel =
          savedRecipient?.model ||
          threadModel?.model ||
          localGlobal?.model ||
          nbDefaults?.model ||
          globalSettings?.default_model ||
          null
        const restoredEffort =
          threadModel?.reasoningEffort ||
          localGlobal?.reasoningEffort ||
          nbDefaults?.reasoning_effort ||
          globalSettings?.default_reasoning_effort ||
          null
        setSelectedModel(restoredModel)
        setSelectedEffort(restoredEffort)
      }

      if (!userTouchedModeRef.current) {
        setMode(localConv?.mode ?? localNb?.mode ?? nbDefaults?.mode ?? "sources_only")
      }

      if (!userTouchedSourcesRef.current) {
        const policy = globalSettings?.new_conversation_source_policy ?? "last_selected"
        const hasSavedCustomSelection =
          Boolean(nbDefaults?.source_selection_customized) ||
          (Array.isArray(nbDefaults?.source_ids) && nbDefaults.source_ids.length > 0)
        notebookSelectionCustomizedRef.current = hasSavedCustomSelection
        if (localConv) {
          setPendingSelection(localConv.sourceIds)
        } else if (policy === "none") {
          setPendingSelection([])
        } else if (policy === "all_ready" || nbDefaults?.select_all_ready) {
          autoFollowReadyRef.current = true
          setPendingSelection("all")
        } else if (localNb !== null) {
          setPendingSelection(localNb.sourceIds)
        } else if (hasSavedCustomSelection && nbDefaults?.source_ids !== undefined) {
          setPendingSelection(nbDefaults.source_ids)
        } else {
          // Brand-new course with no prior explicit selection/clear:
          // auto-select ready sources now AND follow the first source that finishes indexing to ready.
          autoFollowReadyRef.current = true
          setPendingSelection("all")
        }
      }
      setComposerHydrated(true)
    })
    return () => controller.abort()
  }, [notebookId, conversationId])

  // Apply pending source selection once the course source list finishes loading.
  useEffect(() => {
    if (loadingSources || pendingSelection === null) return
    if (!userTouchedSourcesRef.current) {
      const items = pendingSelection === "all"
        ? readySources
        : pendingSelection.flatMap((id) => readySourceMap.get(id) ?? [])
      setSelectedSources(items.slice(0, MAX_SELECTED_SOURCES).map(({ id, filename, version }) => ({
        id, filename, version,
      })))
      if (items.length > 0 && pendingSelection === "all") {
        autoFollowReadyRef.current = false
      }
    }
    setPendingSelection(null)
  }, [loadingSources, pendingSelection, readySourceMap, readySources])

  // Novice auto-select: if a brand-new untouched course starts with 0 ready sources and the
  // user's first uploaded file transitions to ready, auto-select it so they can ask immediately.
  useEffect(() => {
    if (loadingSources || !composerHydrated || pendingSelection !== null) return
    if (!autoFollowReadyRef.current || userTouchedSourcesRef.current) return
    if (selectedSources.length > 0 || readySources.length === 0) return
    setSelectedSources(
      readySources.slice(0, MAX_SELECTED_SOURCES).map(({ id, filename, version }) => ({
        id,
        filename,
        version,
      })),
    )
    autoFollowReadyRef.current = false
  }, [loadingSources, composerHydrated, pendingSelection, selectedSources.length, readySources])

  // Resolve the remote default only after both capability requests settle.
  // Keep local preferences and explicitly pinned recipients intact.
  const storedProvider = remote ? provider : preferredProvider
  const storedProviderId = storedProvider === "hub"
    ? selectedHubProviderId ?? (remote && !orphanedChatSlot ? hubChatSlotProviderId ?? hubProviders[0]?.id : null) ?? null
    : null
  const resolvingProvider = remote && loadingProviders

  // Persist per-conversation, per-course, and global composer preferences cleanly
  useEffect(() => {
    if (!conversationId || resolvingProvider || loadingSources || !composerHydrated || pendingSelection !== null) return

    const sourceIds = selectedSources.map((s) => s.id)
    const customizedNow =
      userTouchedSourcesRef.current ||
      notebookSelectionCustomizedRef.current ||
      sourceIds.length > 0
    if (userTouchedSourcesRef.current) {
      autoFollowReadyRef.current = false
      notebookSelectionCustomizedRef.current = true
    }

    if (customizedNow) {
      saveConversationComposerState(conversationId, {
        mode,
        provider: storedProvider,
        providerId: storedProviderId,
        sourceIds,
        model: selectedModel ?? convDefaultModel ?? null,
        reasoningEffort: selectedEffort ?? convDefaultEffort ?? null,
      })
      saveNotebookSourcesLocalPref(notebookId, { sourceIds, mode })
    }
    if (!syncModels) saveGlobalComposerLocalPref({
      provider: storedProvider,
      providerId: storedProviderId,
      model: selectedModel ?? convDefaultModel ?? null,
      reasoningEffort: selectedEffort ?? convDefaultEffort ?? null,
    })

    void updateNotebookComposerDefaults(notebookId, {
      source_ids: sourceIds,
      select_all_ready: false,
      source_selection_customized: customizedNow,
      mode,
      provider: storedProvider,
      model: selectedModel ?? convDefaultModel ?? "",
      reasoning_effort: selectedEffort ?? convDefaultEffort ?? "",
    }).catch(() => {})
  }, [
    notebookId,
    conversationId,
    loadingSources,
    mode,
    storedProvider,
    storedProviderId,
    resolvingProvider,
    syncModels,
    composerHydrated,
    pendingSelection,
    selectedSources,
    selectedModel,
    selectedEffort,
    convDefaultModel,
    convDefaultEffort,
  ])

  // Keep ready sources & folders synced with sourceCache for active course
  useEffect(() => {
    if (!notebookId) {
      setCourseSources([])
      setCourseFolders([])
      setLoadingSources(false)
      return
    }
    const cached = getCachedSources(notebookId)
    const cachedFolders = getCachedSourceFolders(notebookId)
    if (cachedFolders) {
      setCourseFolders(cachedFolders)
    } else {
      void listSourceFolders(notebookId)
        .then((folders) => {
          if (activeScopeRef.current.notebookId === notebookId) {
            setCourseFolders(setCachedSourceFolders(notebookId, folders))
          }
        })
        .catch(() => {})
    }
    if (cached) {
      setCourseSources(cached)
      setLoadingSources(false)
      reconcileSelectionWithSources(cached, notebookId)
    } else {
      setCourseSources([])
      setLoadingSources(true)
      void refreshCourseSources(notebookId)
    }
    const unsubSources = subscribeSourcesCache(notebookId, () => {
      const latest = getCachedSources(notebookId)
      if (latest && activeScopeRef.current.notebookId === notebookId) {
        setCourseSources(latest)
        setLoadingSources(false)
        reconcileSelectionWithSources(latest, notebookId)
      }
    })
    const unsubFolders = subscribeSourceFoldersCache(notebookId, () => {
      const latest = getCachedSourceFolders(notebookId)
      if (latest && activeScopeRef.current.notebookId === notebookId) {
        setCourseFolders(latest)
      }
    })
    const handleExternalUpdate = (event: Event) => {
      const detail = (event as CustomEvent<{ notebookId?: string }>).detail
      if (!detail?.notebookId || detail.notebookId === notebookId) {
        void refreshCourseSources(notebookId)
      }
    }
    window.addEventListener(SOURCES_UPDATED_EVENT, handleExternalUpdate)
    return () => {
      unsubSources()
      unsubFolders()
      window.removeEventListener(SOURCES_UPDATED_EVENT, handleExternalUpdate)
    }
  }, [notebookId, reconcileSelectionWithSources, refreshCourseSources])

  useEffect(() => {
    const consumePending = () => {
      const pending = consumeForgeTutorDraft(notebookId, conversationId)
      if (pending?.prompt.trim()) {
        setQuestionInput(pending.prompt)
        setExamDraft(pending.examSelection ? { scope: examScope, value: pending.examSelection } : null)
        if (pending.examSelection) setMode((current) => current === "sources_only" ? "mixed" : current)
        window.requestAnimationFrame(() => {
          const el = composerInputRef.current
          if (el) {
            el.focus()
            const len = pending.prompt.length
            try {
              el.setSelectionRange(len, len)
            } catch {
              // ignore selection errors
            }
          }
        })
      }
    }
    consumePending()
    const onPrefill = () => consumePending()
    window.addEventListener(FORGE_PREFILL_EVENT, onPrefill)
    return () => window.removeEventListener(FORGE_PREFILL_EVENT, onPrefill)
  }, [conversationId, examScope, notebookId, setQuestionInput])

  const catalogRevision = useRef(0)
  useEffect(() => {
    const ready = (event: Event) => {
      catalogRevision.current++
      setModelCatalog((event as CustomEvent<ModelCatalogResponse>).detail)
      setLoadingCatalog(false)
    }
    window.addEventListener(DIRECTORY_READY, ready)
    return () => window.removeEventListener(DIRECTORY_READY, ready)
  }, [])

  const loadModelCatalog = useCallback((refresh = false, signal?: AbortSignal) => {
    const revision = ++catalogRevision.current
    setLoadingCatalog(true)
    getKnowledgeModelCatalog({ refresh, signal })
      .then((res) => {
        if (revision !== catalogRevision.current || signal?.aborted) return
        setModelCatalog(res)
        setLoadingCatalog(false)
      })
      .catch(() => {
        if (revision !== catalogRevision.current || signal?.aborted) return
        setLoadingCatalog(false)
      })
  }, [])

  const refreshContextUsage = useCallback(
    (targetNb: string, targetConv: string, signal?: AbortSignal) => {
      if (!targetNb || !targetConv) return
      const read = ++contextRead.current
      return getConversationContext(targetNb, targetConv, { signal })
        .then((res) => {
          if (
            read !== contextRead.current ||
            signal?.aborted ||
            activeScopeRef.current.notebookId !== targetNb ||
            activeScopeRef.current.conversationId !== targetConv
          ) {
            return
          }
          setContextUsage(res)
        })
        .catch(() => {
          // Keep previous context snapshot on transient failure
        })
    },
    [],
  )

  // Refresh context usage and follow-up preference immediately when learning settings change
  useEffect(() => {
    const handler = (event: Event) => {
      const changedNotebook = (event as CustomEvent<{ notebookId?: string | null }>).detail?.notebookId
      void fetchGlobalLearningSettings()
        .then((settings) => {
          if (typeof settings.followup_suggestion_enabled === "boolean") {
            setFollowupSuggestionEnabled(settings.followup_suggestion_enabled)
          }
        })
        .catch(() => {})
      if (changedNotebook && changedNotebook !== notebookId) return
      refreshContextUsage(notebookId, conversationId)
    }
    window.addEventListener(LEARNING_SETTINGS_CHANGED_EVENT, handler)
    return () => window.removeEventListener(LEARNING_SETTINGS_CHANGED_EVENT, handler)
  }, [notebookId, conversationId, refreshContextUsage])

  const handleContextSettingsChange = useCallback(
    async (patch: Partial<Pick<GlobalLearningSettings, "context_tier" | "auto_compact_enabled">>) => {
      setSavingContextSettings(true)
      setContextSettingsError(null)
      try {
        const nbSettings = await fetchNotebookLearningSettings(notebookId)
        if (nbSettings.override.enabled) {
          await updateNotebookLearningSettings(notebookId, { ...nbSettings.override, ...patch })
        } else {
          await updateGlobalLearningSettings({ ...nbSettings.global_settings, ...patch })
        }
        await refreshContextUsage(notebookId, conversationId)
      } catch (err) {
        setContextSettingsError(formatErrorMessage(err, "保存上下文设置失败，请重试。"))
      } finally {
        setSavingContextSettings(false)
      }
    },
    [notebookId, conversationId, refreshContextUsage],
  )

  // Query local workspace provider capability & Provider Hub configs
  useEffect(() => {
    let pending: AbortController | undefined
    const loadCapAndHub = () => {
      pending?.abort()
      const controller = new AbortController()
      pending = controller
      setLoadingProviders(true)
      const capPromise = getKnowledgeProviderCapability(controller.signal)
        .then((cap) => {
          if (controller.signal.aborted) return
          setResponsesAvailable(Boolean(cap?.responses_available))
          setAttachmentRecipients(cap)
        })
        .catch(() => {
          if (controller.signal.aborted) return
          setResponsesAvailable(false)
          setAttachmentRecipients(null)
        })
      const hubPromise = fetchProvidersOverview()
        .then((data) => {
          if (controller.signal.aborted) return
          const enabled = data.providers.filter(
            (p) => p.enabled && p.models.some((m) => isProviderChatModel(p, m)),
          )
          setHubLoadFailed(false)
          setHubProviders(enabled)
          setSearchConfig(data.slots.find(s => s.slot === "web_search")?.config as SearchConfig | undefined)
          const chatSlot = data.slots.find((s) => s.slot === "chat")
          // Keep missing bindings visible so an unavailable recipient cannot become the first platform.
          setSubscriptionSlot(chatSlot?.provider_kind === "codex_siwc" ? chatSlot.model_id.trim() : null)
          const slotPid = chatSlot?.provider_id ?? null
          setOrphanedChatSlot(Boolean(!slotPid && !chatSlot?.provider_kind && chatSlot?.model_id))
          const slotMid =
            slotPid && chatSlot?.model_id && chatSlot.model_id.trim()
              ? chatSlot.model_id.trim()
              : null
          setHubChatSlotProviderId(slotPid)
          setHubChatSlotModelId(slotMid)
        })
        .catch(() => {
          if (controller.signal.aborted) return
          setHubLoadFailed(true)
          setSearchConfig(undefined)
          setHubProviders([])
        })
      void Promise.allSettled([capPromise, hubPromise]).then(() => {
        if (!controller.signal.aborted) setLoadingProviders(false)
      })
    }
    loadCapAndHub()
    const handleHubChanged = () => loadCapAndHub()
    window.addEventListener(PROVIDER_HUB_CHANGED_EVENT, handleHubChanged)
    return () => {
      pending?.abort()
      window.removeEventListener(PROVIDER_HUB_CHANGED_EVENT, handleHubChanged)
    }
  }, [notebookId, conversationId, attempt])

  // Automatically load the authorized model catalog when subscription provider is active
  useEffect(() => {
    const reset = () => {
      catalogRevision.current++
      setModelCatalog(null)
      setLoadingCatalog(false)
      if (responsesAvailable && provider === "responses") loadModelCatalog(false)
    }
    // A new login can leave the boolean capability unchanged, even for
    // another account. Discard both the displayed and pending old lists.
    window.addEventListener("exam-consent-complete", reset)
    return () => window.removeEventListener("exam-consent-complete", reset)
  }, [provider, loadModelCatalog, responsesAvailable])

  useEffect(() => {
    if (!responsesAvailable) {
      catalogRevision.current++
      setModelCatalog(null)
      setLoadingCatalog(false)
      return
    }
    if (provider !== "responses") return
    const controller = new AbortController()
    loadModelCatalog(false, controller.signal)
    return () => controller.abort()
  }, [provider, loadModelCatalog, responsesAvailable])

  // Load saved conversation model/reasoning defaults and context window usage
  useEffect(() => {
    if (!notebookId || !conversationId) return
    const controller = new AbortController()
    const targetNb = notebookId
    const targetConv = conversationId

    listConversations(targetNb, controller.signal)
      .then((items) => {
        if (
          controller.signal.aborted ||
          activeScopeRef.current.notebookId !== targetNb ||
          activeScopeRef.current.conversationId !== targetConv
        ) {
          return
        }
        const hit = items.find((c) => c.id === targetConv)
        if (hit) {
          setConvDefaultModel(hit.default_model ?? null)
          setConvDefaultEffort(hit.default_reasoning_effort ?? null)
        }
      })
      .catch(() => {})

    refreshContextUsage(targetNb, targetConv, controller.signal)
    return () => controller.abort()
  }, [notebookId, conversationId, attempt, refreshContextUsage])

  const sync=useConversationRefresh()
  const writing=activeTurn?.status==="running" || !!switchingVersionMsgId || savingTitle ||
    attachmentsBusy || !!savingAttIds.size || !!uiWrites || compacting || savingModelDefault
  const active=sync.active.has(conversationId)
  const loaded=useRef("")
  const scope=JSON.stringify([notebookId,conversationId])
  useConversationRead(notebookId,conversationId,active ? sync.generation : 0,attempt,
    writing || !conversationId || (!active && loaded.current===scope), (signal,current)=>{
      const initial=loaded.current!==scope
      if(initial)setState(prev=>prev.notebookId===notebookId && prev.conversationId===conversationId
        ? {...prev,loading:true,error:null}
        : createInitialThreadState(notebookId,conversationId))
      void listConversationMessages(notebookId,conversationId,signal).then(items=>{
        if(!current() || activeScopeRef.current.activeRunId)return
        loaded.current=scope
        setState(prev=>{
          if(prev.notebookId!==notebookId || prev.conversationId!==conversationId)return prev
          // Keep unchanged messages referentially stable (charts, selection, scroll).
          const known=new Map(prev.messages.map(m=>[m.id,m]))
          const messages=mergeHistoryMessages(prev.messages,items.map(item=>{
            const old=known.get(item.id)
            return old && JSON.stringify(old)===JSON.stringify(item) ? old : item
          }),conversationId)
          if(!prev.loading && !prev.error && messages.length===prev.messages.length &&
            messages.every((m,i)=>m===prev.messages[i]))return prev
          return {...prev,messages,loading:false,error:null}
        })
      }).catch(error=>{
        if(!current() || !initial)return
        setState(prev=>({...prev,loading:false,error:formatErrorMessage(error,"读取历史消息失败，请重试。")}))
      })
    })

  const effective =
    state.notebookId === notebookId && state.conversationId === conversationId
      ? state
      : createInitialThreadState(notebookId, conversationId)

  const completedTurns = useMemo(
    () => extractCompletedTurns(effective.messages),
    [effective.messages],
  )

  const turnIndexByMsgId = useMemo(() => {
    const map = new Map<string, number>()
    for (const t of completedTurns) {
      map.set(t.assistantMessageId, t.turnIndex)
    }
    return map
  }, [completedTurns])

  const handleOpenMultiSaveNote = useCallback(async () => {
    const picked = completedTurns.filter((t) => selectedTurnIds.has(t.assistantMessageId))
    if (picked.length === 0) return
    const items: SaveToNoteTurnItem[] = []
    for (const turn of picked) {
      const distilled = await distillTurnForTarget(turn, {
        target: "note",
        includeImages: true,
        includeWidgetHtml: false,
      })
      items.push({
        markdown: distilled.answerMarkdown,
        userQuestion: turn.userQuestion || null,
        attachments: turn.attachments?.map(currentAttachment),
        citations: turn.citations,
        webMessageId: turn.parsed.kind !== "v1" && turn.parsed.answer.web_citations?.length ? turn.assistantMessageId : undefined,
      })
    }
    if (items.length === 1) {
      const single = items[0]
      setSaveNoteDraft({
        title: (single.userQuestion || localTitle || conversationTitle || "课程问答笔记").slice(0, 36),
        markdown: single.markdown,
        userQuestion: single.userQuestion,
        attachments: single.attachments,
        citations: single.citations,
        webMessageId: single.webMessageId,
      })
      return
    }
    const baseTitle = (localTitle || conversationTitle || "课程问答").slice(0, 28)
    setSaveNoteDraft({
      title: `${baseTitle}（${items.length} 轮笔记）`,
      markdown: items.map((it) => it.markdown).join("\n\n---\n\n"),
      turns: items,
    })
  }, [completedTurns, conversationTitle, currentAttachment, localTitle, selectedTurnIds])

  useLayoutEffect(() => {
    const box = messagesScrollRef.current
    if (box && followingMessagesRef.current) {
      box.scrollTop = box.scrollHeight
      prevScrollTopRef.current = box.scrollTop
      autoScrollUntilRef.current = 0
    }
  }, [activeTurn, effective.messages.length, effective.loading])

  const isRunningTurn = activeTurn?.status === "running"

  useEffect(() => {
    onConversationStreamingChange?.(conversationId, isRunningTurn)
    return () => {
      if (isRunningTurn) {
        onConversationStreamingChange?.(conversationId, false)
      }
    }
  }, [conversationId, isRunningTurn, onConversationStreamingChange])

  const handleBranchReply = useCallback(
    async (messageId: string) => {
      if (!onBranchFromMessage || branchingMsgId) return
      setBranchingMsgId(messageId)
      try {
        await onBranchFromMessage({ notebookId, conversationId, messageId })
      } finally {
        setBranchingMsgId(null)
      }
    },
    [branchingMsgId, conversationId, notebookId, onBranchFromMessage],
  )

  function selectAllReadySources() {
    if (isRunningTurn || readySources.length === 0) return
    userTouchedSourcesRef.current = true
    setSelectionNotice(null)
    setComposerError(null)
    const limited = readySources.slice(0, MAX_SELECTED_SOURCES)
    if (readySources.length > MAX_SELECTED_SOURCES) {
      setSelectionNotice(`已选中前 ${MAX_SELECTED_SOURCES} 份资料（单次上限）。`)
    }
    setSelectedSources(
      limited.map((s) => ({ id: s.id, filename: s.filename, version: s.version })),
    )
  }

  function clearAllSelectedSources() {
    if (isRunningTurn) return
    userTouchedSourcesRef.current = true
    setSelectionNotice(null)
    setSelectedSources([])
  }

  function toggleFolderSourcesSelection(items: readonly SourceItem[]) {
    if (isRunningTurn || items.length === 0) return
    userTouchedSourcesRef.current = true
    setSelectionNotice(null)
    setComposerError(null)
    setSelectedSources((prev) => {
      const prevIds = new Set(prev.map((e) => e.id))
      const allSelected = items.every((item) => prevIds.has(item.id))
      if (allSelected) {
        const removeIds = new Set(items.map((item) => item.id))
        return prev.filter((e) => !removeIds.has(e.id))
      }
      const next = [...prev]
      for (const item of items) {
        if (prevIds.has(item.id)) continue
        if (next.length >= MAX_SELECTED_SOURCES) {
          setSelectionNotice(`单次最多选择 ${MAX_SELECTED_SOURCES} 份资料。`)
          break
        }
        next.push({ id: item.id, filename: item.filename, version: item.version })
        prevIds.add(item.id)
      }
      return next
    })
  }

  function toggleSourceSelection(item: SourceItem) {
    if (isRunningTurn || item.notebook_id !== notebookId) return
    userTouchedSourcesRef.current = true
    setSelectionNotice(null)
    setComposerError(null)
    setSelectedSources((prev) => {
      const exists = prev.some((entry) => entry.id === item.id)
      if (exists) {
        return prev.filter((entry) => entry.id !== item.id)
      }
      if (prev.length >= MAX_SELECTED_SOURCES) {
        setSelectionNotice(`单次最多选择 ${MAX_SELECTED_SOURCES} 份资料。`)
        return prev
      }
      return [
        ...prev,
        { id: item.id, filename: item.filename, version: item.version },
      ]
    })
  }

  function removeSelectedSource(sourceId: string) {
    if (isRunningTurn) return
    userTouchedSourcesRef.current = true
    setSelectionNotice(null)
    setSelectedSources((prev) => prev.filter((entry) => entry.id !== sourceId))
  }


  function toggleMoreEvidence(messageId: string) {
    setExpandedMoreEvidence((prev) => {
      const next = new Set(prev)
      if (next.has(messageId)) {
        next.delete(messageId)
      } else {
        next.add(messageId)
      }
      return next
    })
  }

  function toggleRawExcerpt(key: string) {
    setRawExcerptKeys((prev) => {
      const next = new Set(prev)
      if (next.has(key)) {
        next.delete(key)
      } else {
        next.add(key)
      }
      return next
    })
  }

  function toggleManualAidTrigger(kind: LearningAidKind) {
    if (isRunningTurn) return
    setManualAidTriggers((prev) => {
      const next = new Set(prev)
      if (next.has(kind)) {
        next.delete(kind)
      } else {
        next.add(kind)
      }
      return next
    })
  }

  function persistGlobalProviderModel(patch: {
    default_provider?: ProviderName
    default_provider_id?: string
    default_model?: string
    default_reasoning_effort?: string
  }) {
    if (syncModels && patch.default_provider) {
      saveGlobalComposerLocalPref({
        provider: patch.default_provider,
        providerId: patch.default_provider_id || null,
        model: patch.default_model || null,
        reasoningEffort: patch.default_reasoning_effort || null,
      })
      if (remote && !isPersonalCloud()) return
    }
    void updateGlobalComposerDefaults(patch).catch(() => {})
  }

  useEffect(() => {
    const restored = (event: Event) => {
      if ((event as CustomEvent).detail !== "composerModel" || isRunningTurn || draftChannel || questionInput || pendingAttachments.length) return
      const saved = loadGlobalComposerLocalPref()
      if (!saved) return
      userTouchedModelRef.current = userTouchedProviderRef.current = true
      setExplicitSubscription(saved.provider === "responses")
      setPreferredProvider(saved.provider)
      setSelectedHubProviderId(saved.providerId ?? null)
      setSelectedModel(saved.model)
      setSelectedEffort(saved.reasoningEffort)
    }
    window.addEventListener("exam:model-restored", restored)
    return () => window.removeEventListener("exam:model-restored", restored)
  }, [isRunningTurn, draftChannel, questionInput, pendingAttachments.length])

  const subscriptionHubProviders = useMemo(
    () => hubProviders.filter((p) => isSubscriptionOrCliProvider(p)),
    [hubProviders],
  )

  const apiHubProviders = useMemo(
    () => hubProviders.filter((p) => !isSubscriptionOrCliProvider(p)),
    [hubProviders],
  )

  const activeHubProvider = useMemo(
    () => selectedHubProviderId
      ? hubProviders.find((p) => p.id === selectedHubProviderId) ?? null
      : orphanedChatSlot ? null : hubChatSlotProviderId
        ? hubProviders.find((p) => p.id === hubChatSlotProviderId) ?? null
        : hubProviders[0] ?? null,
    [hubProviders, selectedHubProviderId, hubChatSlotProviderId, orphanedChatSlot],
  )

  const activeCamp: ModelCamp =
    provider === "responses" ||
    (provider === "hub" && activeHubProvider !== null && isSubscriptionOrCliProvider(activeHubProvider))
      ? "subscription_cli"
      : "api"

  const visibleCamp: ModelCamp = pickerCampOverride ?? activeCamp

  useEffect(() => {
    if (provider === "responses" && responsesAvailable) {
      lastSubSelectionRef.current = { kind: "responses" }
    } else if (provider === "hub" && activeHubProvider) {
      if (isSubscriptionOrCliProvider(activeHubProvider)) {
        lastSubSelectionRef.current = { kind: "hub", providerId: activeHubProvider.id }
      } else {
        lastApiProviderIdRef.current = activeHubProvider.id
      }
    }
  }, [activeHubProvider, provider, responsesAvailable])

  const activeHubModels = useMemo(
    () => activeHubProvider?.models.filter((m) => isProviderChatModel(activeHubProvider, m)) ?? [],
    [activeHubProvider],
  )

  const campHubProviders =
    visibleCamp === "subscription_cli" ? subscriptionHubProviders : apiHubProviders

  const modelOptions = useMemo(() => {
    const term = hubModelSearch.trim().toLowerCase()
    const activeInCamp =
      activeHubProvider && campHubProviders.some((p) => p.id === activeHubProvider.id)
        ? activeHubProvider
        : null
    const providers = term ? campHubProviders : activeInCamp ? [activeInCamp] : []
    return providers.flatMap(platform => platform.models.filter(model => {
      const vendor = model.vendor ? VENDOR_DISPLAY_LABELS[model.vendor] ?? model.vendor : ""
      return isProviderChatModel(platform, model) &&
        `${platform.name} ${vendor} ${model.id} ${model.display_name}`.toLowerCase().includes(term)
    }).map(model => ({ platform, model })))
  }, [activeHubProvider, campHubProviders, hubModelSearch])

  const activeHubModelEntry = useMemo(() => {
    const explicitId = selectedModel ?? convDefaultModel
    if (explicitId) {
      const explicit = activeHubModels.find((m) => m.id === explicitId)
      if (explicit) return explicit
      if (selectedHubProviderId && selectedModel && preferredProvider === "hub") return null
    }
    if (
      activeHubProvider &&
      hubChatSlotProviderId === activeHubProvider.id &&
      hubChatSlotModelId
    ) {
      return activeHubModels.find((m) => m.id === hubChatSlotModelId) ?? null
    }
    return activeHubModels[0] ?? null
  }, [activeHubModels, activeHubProvider, convDefaultModel, hubChatSlotModelId, hubChatSlotProviderId, selectedModel, selectedHubProviderId, preferredProvider])

  // V4 Hub uses adaptive reasoning unless the user explicitly selects a supported tier.
  const hubEfforts = activeHubModelEntry?.reasoning_efforts
  const savedHubEffort = selectedEffort ?? convDefaultEffort
  const hubEffort = hubEfforts?.length
    ? savedHubEffort && hubEfforts.includes(savedHubEffort) ? savedHubEffort : "auto"
    : null

  const recipientUnavailable = unconfirmedDraft || (provider === "hub"
    ? !activeHubProvider || !activeHubModelEntry || Boolean(draftRevision && draftRevision !== activeHubProvider.recipient_revision)
    : !responsesAvailable)

  const needsHubReload = hubLoadFailed && (provider === "hub" || !explicitSubscription)
  const [draftSubscriptionModel, setDraftSubscriptionModel] = useState<string | null>(null)
  // An old notebook can remember a Hub model without its platform. Never apply it to the subscription.
  const selectedSubscriptionModel = preferredProvider === "responses" ? selectedModel : null
  const subscriptionModel = selectedSubscriptionModel ?? draftSubscriptionModel ?? convDefaultModel ?? (subscriptionSlot || null)
  const activeModelSlug = subscriptionModel ?? modelCatalog?.default_model ?? modelCatalog?.models[0]?.slug ?? null
  const hasDraft = Boolean(questionInput || pendingAttachments.length || examSelection || recovery !== "ready")
  useTabWork(hasDraft || attachmentsBusy || isRunningTurn || !!photos)
  useLayoutEffect(()=>{
    if(notebookId && conversationId)trackEmpty(notebookId,conversationId,
      !hasDraft && !attachmentsBusy && composerHydrated && !effective.loading && !effective.error &&
      !effective.messages.length && !isRunningTurn && !isRunningTurnRef.current)
  },[notebookId,conversationId,hasDraft,attachmentsBusy,composerHydrated,effective.loading,effective.error,effective.messages.length,isRunningTurn])


  // Pin even an automatically chosen recipient once a draft has content.
  useEffect(() => {
    if (!hasDraft) {
      setDraftChannel(undefined)
      setDraftRevision(undefined)
      setUnconfirmedDraft(false)
      setDraftSubscriptionModel(null)
      saveDraftRecipient(notebookId, conversationId, null)
      return
    }
    if (!composerHydrated || loadingProviders || recipientUnavailable) return
    if (provider === "hub" && activeHubProvider && activeHubModelEntry) {
      setDraftChannel("hub")
      setDraftRevision(activeHubProvider.recipient_revision)
      setDraftSubscriptionModel(null)
      setSelectedHubProviderId(activeHubProvider.id)
      setSelectedModel(activeHubModelEntry.id)
      setPreferredProvider("hub")
      saveDraftRecipient(notebookId, conversationId, {
        provider: "hub", providerId: activeHubProvider.id, model: activeHubModelEntry.id,
        revision: activeHubProvider.recipient_revision,
      })
    } else if (provider === "responses") {
      setDraftChannel("responses")
      if (activeModelSlug && !selectedSubscriptionModel) setDraftSubscriptionModel(activeModelSlug)
      saveDraftRecipient(notebookId, conversationId, { provider: "responses", model: activeModelSlug ?? undefined })
    }
  }, [notebookId, conversationId, hasDraft,
    composerHydrated, loadingProviders, recipientUnavailable, provider, activeHubProvider, activeHubModelEntry, selectedSubscriptionModel, activeModelSlug])

  const handleQuickUploadFiles = useCallback(
    async (files: readonly File[]) => {
      if (!notebookId || files.length === 0 || isRunningTurn) return
      const targetNb = notebookId
      setComposerError(null)
      setOpenMenu(null)
      setQuickUploadStatus(`正在上传 ${files.length} 份文件到「补充资料」…`)
      const uploadedReady: SelectedSourceRef[] = []
      const errors: string[] = []
      for (const file of files) {
        try {
          let src = await uploadSource(targetNb, file, undefined, null, {
            folderKind: "supplementary",
            dedupeReuse: true,
          })
          if (src.index_status !== "ready" && src.index_status !== "unsupported") {
            setQuickUploadStatus(`正在解析并索引「${src.filename}」…`)
            if (src.index_status === "not_indexed" || src.index_status === "failed") {
              src = await indexSource(targetNb, src.id)
            }
            for (let i = 0; i < 15 && src.index_status === "indexing"; i += 1) {
              await new Promise((resolve) => window.setTimeout(resolve, 300))
              const latest = await listSources(targetNb)
              src = latest.find((source) => source.id === src.id) ?? src
            }
          }
          if (src.index_status === "ready") {
            uploadedReady.push({
              id: src.id,
              filename: src.filename,
              version: src.version,
            })
          } else if (src.index_status === "indexing" || src.index_status === "not_indexed") {
            errors.push(`${src.filename}：已上传，索引完成后可从资料列表选择。`)
          } else {
            errors.push(`${src.filename}：已上传，当前无法检索（${getIndexStatusLabel(src.index_status)}）。`)
          }
        } catch (err) {
          errors.push(
            `${file.name}：${formatErrorMessage(err, "上传或解析失败。")}`,
          )
        }
      }
      try {
        const [freshSources, freshFolders] = await Promise.all([
          listSources(targetNb),
          listSourceFolders(targetNb),
        ])
        if (activeScopeRef.current.notebookId === targetNb) {
          setCourseSources(setCachedSources(targetNb, freshSources))
          setCourseFolders(setCachedSourceFolders(targetNb, freshFolders))
          window.dispatchEvent(
            new CustomEvent(SOURCES_UPDATED_EVENT, { detail: { notebookId: targetNb } }),
          )
          if (uploadedReady.length > 0) {
            userTouchedSourcesRef.current = true
            setSelectedSources((prev) => {
              const existing = new Set(prev.map((p) => p.id))
              const next = [...prev]
              for (const item of uploadedReady) {
                if (!existing.has(item.id) && next.length < MAX_SELECTED_SOURCES) {
                  next.push(item)
                  existing.add(item.id)
                }
              }
              return next
            })
            if (mode === "free") {
              setMode("mixed")
            }
          }
        }
      } catch {
        // ignore refresh failure
      }
      setQuickUploadStatus(null)
      if (errors.length > 0) {
        setComposerError(errors.join("；"))
      } else if (uploadedReady.length > 0) {
        setCompactNotice(
          `已归入「补充资料」并自动选中：${uploadedReady.map((s) => s.filename).join("、")}`,
        )
      }
    },
    [isRunningTurn, mode, notebookId],
  )

  const handleUploadTempAttachments = useCallback(
    async (files: readonly File[], uploadId?: string): Promise<File[] | undefined> => {
      if (!notebookId || files.length === 0 || isRunningTurn) return
      if (attachmentOp.current || failedRemoval || recovery !== "ready") {
        setComposerError("请先完成当前附件操作，再添加新附件。")
        return
      }
      const existingImgCount = pendingAttachments.filter((a) => a.kind === "image").length
      const existingDocCount = pendingAttachments.filter((a) => a.kind === "document").length
      const incomingImages = files.filter(
        (f) => f.type.startsWith("image/") || /\.(png|jpe?g|webp|bmp|gif)$/i.test(f.name),
      )
      const incomingDocs = files.filter((f) => !incomingImages.includes(f))
      if (existingImgCount + incomingImages.length > 9) {
        setComposerError("单轮最多上传 9 张图片，请先移除部分图片后再添加。")
        return
      }
      if (existingDocCount + incomingDocs.length > 3) {
        setComposerError("单轮最多附带 3 份临时文档，更多资料请存入本课资料库。")
        return
      }
      if (incomingImages.some(file => file.size > 20 * 1024 * 1024)) {
        setComposerError("单张图片超过 20 MB 上限。")
        return
      }
      if (incomingDocs.some(file => file.size > 25 * 1024 * 1024)) {
        setComposerError("临时文档超过 25 MB 上限，请改用课程资料。")
        return
      }
      setComposerError(null)
      setOpenMenu(null)
      const op = Symbol()
      attachmentOp.current = op
      setUploadingAttachments(true)
      try {
        const uploaded = await uploadChatAttachments(notebookId, files, conversationId, uploadId)
        if (attachmentOp.current !== op) {
          // The composer was closed or switched while the upload was in flight.
          await Promise.allSettled(uploaded.map((a) => deleteChatAttachment(notebookId, a.id)))
          return
        }
        changeItems([...pendingAttachments, ...uploaded])
        if (uploaded.length === files.length) return []
        const remaining = [...files]
        for (const item of uploaded) {
          const index = remaining.findIndex(file => file.name === item.filename)
          if (index >= 0) remaining.splice(index, 1)
        }
        return remaining
      } catch (err) {
        if (attachmentOp.current !== op) return
        setComposerError(formatErrorMessage(err, "上传临时附件失败，请检查文件格式与大小。"))
      } finally {
        if (attachmentOp.current === op) {
          attachmentOp.current = null
          setUploadingAttachments(false)
        }
      }
    },
    [changeItems, conversationId, failedRemoval, isRunningTurn, notebookId, pendingAttachments, recovery],
  )

  const handleRemovePendingAttachment = useCallback(
    async (attachmentId: string) => {
      if (!notebookId || attachmentOp.current || (failedRemoval && failedRemoval !== attachmentId)) return
      const op = Symbol()
      attachmentOp.current = op
      setRemovingId(attachmentId)
      setComposerError(null)
      try {
        await deleteChatAttachment(notebookId, attachmentId)
        if (attachmentOp.current !== op) return
        changeItems(pendingAttachments.filter((a) => a.id !== attachmentId))
        setFailedRemoval(null)
      } catch {
        if (attachmentOp.current === op) setFailedRemoval(attachmentId)
      } finally {
        if (attachmentOp.current === op) {
          attachmentOp.current = null
          setRemovingId(null)
        }
      }
    },
    [changeItems, failedRemoval, notebookId, pendingAttachments],
  )

  const handleSaveAttachmentToSources = useCallback(
    async (attachmentId: string) => {
      if (!notebookId || savingAttIds.has(attachmentId)) return
      setSavingAttIds((prev) => new Set(prev).add(attachmentId))
      try {
        const res = await saveChatAttachmentToSources(notebookId, attachmentId)
        setPendingAttachments((prev) =>
          prev.map((a) => (a.id === attachmentId ? { ...a, saved_source_id: res.source_id } : a)),
        )
        setState((prev) => ({
          ...prev,
          messages: prev.messages.map((m) =>
            m.attachments?.some((a) => a.id === attachmentId)
              ? {
                  ...m,
                  attachments: m.attachments.map((a) =>
                    a.id === attachmentId ? { ...a, saved_source_id: res.source_id } : a,
                  ),
                }
              : m,
          ),
        }))
        try {
          const [freshSources, freshFolders] = await Promise.all([
            listSources(notebookId),
            listSourceFolders(notebookId),
          ])
          setCourseSources(setCachedSources(notebookId, freshSources))
          setCourseFolders(setCachedSourceFolders(notebookId, freshFolders))
          window.dispatchEvent(
            new CustomEvent(SOURCES_UPDATED_EVENT, { detail: { notebookId } }),
          )
        } catch {
          // ignore cache refresh error
        }
        setCompactNotice(
          res.already_saved
            ? "该附件已存入本课「补充资料」。"
            : `已存入本课「补充资料」${res.filename ? `：${res.filename}` : ""}。`,
        )
      } catch (err) {
        setComposerError(formatErrorMessage(err, "存入本课资料库失败。"))
      } finally {
        setSavingAttIds((prev) => {
          const next = new Set(prev)
          next.delete(attachmentId)
          return next
        })
      }
    },
    [notebookId, savingAttIds],
  )

  const handleOpenMistakeImport = useCallback(
    (userMessageId: string, assistantMessageId: string) => {
      setMistakeModalTarget({ userMessageId, assistantMessageId })
    },
    [],
  )

  const handleComposerPaste = useCallback(
    (event: ClipboardEvent<HTMLTextAreaElement>) => {
      if (isRunningTurn || !notebookId) return
      const items = Array.from(event.clipboardData?.items ?? [])
      const imageFiles: File[] = []
      for (const item of items) {
        if (item.kind === "file" && item.type.startsWith("image/")) {
          const raw = item.getAsFile()
          if (raw) {
            const ext =
              raw.type === "image/jpeg"
                ? ".jpg"
                : raw.type === "image/webp"
                  ? ".webp"
                  : ".png"
            const stamp = new Date()
              .toISOString()
              .replace(/[-:T.Z]/g, "")
              .slice(0, 14)
            const named = new File(
              [raw],
              raw.name && /\.(png|jpe?g|webp)$/i.test(raw.name)
                ? raw.name
                : `截图_${stamp}${ext}`,
              { type: raw.type || "image/png" },
            )
            imageFiles.push(named)
          }
        }
      }
      if (imageFiles.length > 0) {
        event.preventDefault()
        void handleUploadTempAttachments(imageFiles)
      }
    },
    [handleUploadTempAttachments, isRunningTurn, notebookId],
  )

  useEffect(() => {
    if (!isDragOverComposer) return
    const clear = () => setIsDragOverComposer(false)
    const leave = (event: globalThis.DragEvent) => {
      if (!event.relatedTarget) clear()
    }
    window.addEventListener("drop", clear, true)
    window.addEventListener("dragend", clear)
    window.addEventListener("dragleave", leave)
    window.addEventListener("blur", clear)
    return () => {
      window.removeEventListener("drop", clear, true)
      window.removeEventListener("dragend", clear)
      window.removeEventListener("dragleave", leave)
      window.removeEventListener("blur", clear)
    }
  }, [isDragOverComposer])

  const handleComposerDragOver = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      if (isRunningTurn || !notebookId || sendBlockedByAttachments) return
      if (event.dataTransfer?.types?.includes("Files")) {
        event.preventDefault()
        event.dataTransfer.dropEffect = "copy"
        if (!isDragOverComposer) setIsDragOverComposer(true)
      }
    },
    [isDragOverComposer, isRunningTurn, notebookId, sendBlockedByAttachments],
  )

  const handleComposerDrop = useCallback(
    (event: DragEvent<HTMLDivElement>) => {
      setIsDragOverComposer(false)
      if (isRunningTurn || !notebookId) return
      const files = Array.from(event.dataTransfer?.files ?? [])
      if (files.length > 0) {
        event.preventDefault()
        event.stopPropagation()
        void handleUploadTempAttachments(files)
      }
    },
    [handleUploadTempAttachments, isRunningTurn, notebookId],
  )

  const activeModelEntry = useMemo(() => {
    if (!activeModelSlug || !modelCatalog?.models) return null
    return modelCatalog.models.find((m) => m.slug === activeModelSlug) ?? null
  }, [activeModelSlug, modelCatalog])

  const permission = useSearchPermission(subscribePermission, canSearch, canSearch)
  const choice = searchChoice(mode, provider, activeHubProvider, activeHubModelEntry, activeModelSlug,
    searchConfig, remote, account()?.profile === "personal", permission)
  const singleTurn = remote && account()?.profile !== "personal"
  const consentKey = "web-always:" + JSON.stringify([notebookId, conversationId])
  const webScope = JSON.stringify([account()?.name, notebookId, conversationId, mode])
  const restoredKey = useRef("")
  useEffect(() => {
    // Local consent lasts for this session only. Remote storage is account and gateway scoped.
    if (!remote || composerLoading || !conversationId) return
    if (restoredKey.current === consentKey && !webConsent) return
    try {
      const store = storage("localStorage")
      if (!permission || singleTurn) {
        store.removeItem(consentKey)
      } else if (restoredKey.current !== consentKey) {
        const saved = store.getItem(consentKey)
        const source = choice.sources.find(item => saved === JSON.stringify([webScope, item.target]))
        if (source) setWebConsent({scope:webScope, target:source.target, duration:"always"})
        else store.removeItem(consentKey)
      } else if (webConsent?.duration === "always" && !choice.sources.some(item =>
        item.target === webConsent.target && webConsent.scope === webScope)) {
        store.removeItem(consentKey)
      }
      restoredKey.current = consentKey
    } catch { /* Storage is optional. Never infer consent on failure. */ }
  }, [composerLoading, conversationId, consentKey, permission, singleTurn, webScope, choice.sources, webConsent])
  const web = webSelection(choice, webConsent, webScope)
  const webEnabled = permission && web.enabled
  const staleWebConsent = webConsent && (!permission || webConsent.scope !== webScope || webConsent.target !== web.source?.target)
  useEffect(() => {
    if (!staleWebConsent) return
    setWebConsent(null)
    if (webConsent?.duration !== "off" && webConsent?.scope === webScope) {
      setComposerError("联网接收方已变化，联网已关闭，请重新选择。")
    }
  }, [staleWebConsent, webConsent, webScope])

  const activeEffortValue = useMemo(() => {
    const candidate = selectedEffort ?? convDefaultEffort
    if (candidate) return candidate
    return null
  }, [activeModelEntry, convDefaultEffort, selectedEffort])

  async function handleSaveConversationModelDefault() {
    if (!notebookId || !conversationId || savingModelDefault) return
    setSavingModelDefault(true)
    try {
      const updated = await updateConversation(notebookId, conversationId, {
        default_model: activeModelSlug,
        default_reasoning_effort: activeEffortValue,
      })
      setConvDefaultModel(updated.default_model ?? null)
      setConvDefaultEffort(updated.default_reasoning_effort ?? null)
      setSelectedModel(null)
      setSelectedEffort(null)
      onConversationUpdatedRef.current?.()
    } catch (err) {
      setComposerError(formatErrorMessage(err, "保存会话默认模型失败，请重试。"))
    } finally {
      setSavingModelDefault(false)
    }
  }

  async function handleCompactContext(
    keepRecentTurns = 1,
    customInstruction?: string,
    command?: string,
  ) {
    if (!notebookId || !conversationId || compacting || isRunningTurn) return
    const token = ++compactRequest.current
    setCompacting(true)
    setComposerError(null)
    setCompactNotice(null)
    try {
      const result = await compactConversationContext(notebookId, conversationId, {
        keep_recent_turns: keepRecentTurns,
        custom_instruction: customInstruction,
      })
      if (token !== compactRequest.current) return
      contextRead.current++
      if (command !== undefined) {
        setQuestionInput((current) => current === command ? "" : current)
      }
      setContextUsage(result.context)
      setCompactNotice(
        `已通过 /compact 压缩 ${result.compaction.compacted_turn_count} 轮历史上下文（摘要 ${result.compaction.summary_chars} 字）。`,
      )
    } catch (err) {
      if (token === compactRequest.current) {
        setComposerError(formatErrorMessage(err, "压缩上下文失败，请稍后重试。"))
      }
    } finally {
      if (token === compactRequest.current) setCompacting(false)
    }
  }

  function handleInsertFollowUp(prefill: string) {
    setSelectedQuote(null)
    setQuestionInput((prev) => {
      const trimmed = prev.trim()
      return trimmed ? `${prefill}\n${trimmed}` : prefill
    })
    window.requestAnimationFrame(() => {
      composerInputRef.current?.focus()
    })
  }

  const evaluateMessagesSelection = useCallback(() => {
    const listEl = messagesListRef.current
    const sel = window.getSelection?.() ?? null
    if (!listEl || !sel || sel.isCollapsed || sel.rangeCount === 0) {
      setSelectedQuote(null)
      return
    }
    const anchorNode = sel.anchorNode
    const focusNode = sel.focusNode
    if (!anchorNode || !listEl.contains(anchorNode)) {
      setSelectedQuote(null)
      return
    }
    if (focusNode && !listEl.contains(focusNode)) {
      setSelectedQuote(null)
      return
    }
    const anchorEl =
      anchorNode instanceof Element ? anchorNode : anchorNode.parentElement
    const focusEl =
      focusNode instanceof Element ? focusNode : focusNode?.parentElement ?? null
    if (
      !anchorEl ||
      !anchorEl.closest('[data-role="assistant"]') ||
      anchorEl.closest("input, textarea, [contenteditable='true'], [contenteditable=''], button, select") ||
      focusEl?.closest("input, textarea, [contenteditable='true'], [contenteditable=''], button, select")
    ) {
      setSelectedQuote(null)
      return
    }
    const extracted = extractSelectedText(sel)
    const compactPreview = extracted.replace(/\s+/g, " ").trim()
    if (compactPreview.length < 2) {
      setSelectedQuote(null)
      return
    }
    setSelectedQuote({
      fullText: extracted,
      preview: compactPreview.slice(0, 180),
    })
  }, [])

  useEffect(() => {
    setQuoteCopyState("idle")
    if (quoteCopyTimerRef.current !== null) {
      window.clearTimeout(quoteCopyTimerRef.current)
      quoteCopyTimerRef.current = null
    }
  }, [selectedQuote?.fullText])

  useEffect(() => {
    return () => {
      if (quoteCopyTimerRef.current !== null) {
        window.clearTimeout(quoteCopyTimerRef.current)
      }
    }
  }, [])

  useEffect(() => {
    let timer: number | null = null
    const cancel = () => {
      if (timer !== null) {
        window.clearTimeout(timer)
        timer = null
      }
    }
    const handleSelectionChange = () => {
      const sel = window.getSelection?.() ?? null
      if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
        cancel()
        setSelectedQuote(null)
        return
      }
      cancel()
      timer = window.setTimeout(() => {
        timer = null
        evaluateMessagesSelection()
      }, 120)
    }
    const handlePointerFinish = (event: Event) => {
      const target = event.target instanceof Element ? event.target : null
      if (target?.closest(".sn-selection-followup-bar")) return
      cancel()
      evaluateMessagesSelection()
    }
    document.addEventListener("selectionchange", handleSelectionChange)
    document.addEventListener("touchend", handlePointerFinish, { passive: true })
    document.addEventListener("pointerup", handlePointerFinish)
    return () => {
      cancel()
      document.removeEventListener("selectionchange", handleSelectionChange)
      document.removeEventListener("touchend", handlePointerFinish)
      document.removeEventListener("pointerup", handlePointerFinish)
    }
  }, [evaluateMessagesSelection])

  function handleMessagesSelectionChange() {
    evaluateMessagesSelection()
  }

  async function handleCopySelectedQuote() {
    if (!selectedQuote) return
    const ok = await copyTextSafely(selectedQuote.fullText)
    if (quoteCopyTimerRef.current !== null) {
      window.clearTimeout(quoteCopyTimerRef.current)
    }
    setQuoteCopyState(ok ? "copied" : "failed")
    quoteCopyTimerRef.current = window.setTimeout(() => {
      quoteCopyTimerRef.current = null
      setQuoteCopyState("idle")
    }, 1200)
  }

  function executeTurn(params: ExecuteTurnParams) {
    if (!notebookId || !conversationId || isRunningTurn) return

    const targetNb = notebookId
    const targetConv = conversationId
    const shouldAutoNameOnComplete =
      effective.messages.length === 0 &&
      localTitle.trim() === DEFAULT_UNTITLED_CONVERSATION
    let runId = crypto.randomUUID() as string
    const selectedIds =
      params.turnMode === "free"
        ? []
        : params.sourcesSnapshot.map((s) => s.id)
    const sourceNames =
      params.turnMode === "free"
        ? []
        : params.sourcesSnapshot.map((s) => s.filename)
    const isLive = params.turnProvider === "responses" || params.turnProvider === "hub"
    const useVisualReview =
      params.visualReview === true &&
      isLive &&
      params.turnMode !== "free" &&
      selectedIds.length > 0

    const resolvedHubProviderId =
      params.turnProvider === "hub"
        ? (params.turnHubProviderId ?? activeHubProvider?.id ?? null)
        : null
    const resolvedHubProviderObj =
      resolvedHubProviderId
        ? (hubProviders.find((p) => p.id === resolvedHubProviderId) ?? activeHubProvider)
        : activeHubProvider
    const resolvedHubModels = resolvedHubProviderObj
      ? resolvedHubProviderObj.models.filter((m) => isProviderChatModel(resolvedHubProviderObj, m))
      : activeHubModels
    const resolvedHubModel =
      params.turnProvider === "hub"
        ? (resolvedHubModels.find((m) => m.id === params.turnModel)?.id ??
          params.turnModel ??
          activeHubModelEntry?.id ??
          null)
        : params.turnModel

    const tutorAttachment = params.examSelection
    const selection = tutorAttachment && "kind" in tutorAttachment
      ? {
        kind: tutorAttachment.kind, item_id: tutorAttachment.item_id, question_index: tutorAttachment.question_index,
        include_answers: tutorAttachment.include_answers, screenshots: tutorAttachment.screenshots,
      }
      : tutorAttachment

    const effectiveRetrievalStrategy = params.retrievalStrategy ?? retrievalStrategy

    const retrySnapshot: ExecuteTurnParams = {
      ...params,
      turnHubProviderId: resolvedHubProviderId,
      turnModel: resolvedHubModel,
      retrievalStrategy: effectiveRetrievalStrategy,
      sourcesSnapshot: params.sourcesSnapshot.map((s) => ({ ...s })),
      activeSkillIds: params.activeSkillIds ? [...params.activeSkillIds] : undefined,
      pinSourceIds: params.pinSourceIds ? [...params.pinSourceIds] : undefined,
      attachmentIds: params.attachmentIds ? [...params.attachmentIds] : undefined,
      generationParams: params.generationParams ? { ...params.generationParams } : undefined,
    }

    const input: TurnInput = {
      recipients: params.recipients,
      run_id: runId,
      question: params.questionText,
      ...(params.webTarget ? { web_search: true, web_search_target: params.webTarget } : {}),
      mode: params.turnMode,
      selected_source_ids: selectedIds,
      provider: params.turnProvider,
      ...(params.turnProvider === "hub" && resolvedHubProviderId
        ? { provider_id: resolvedHubProviderId }
        : {}),
      ...(params.learningAids ? { learning_aids: params.learningAids } : {}),
      ...(useVisualReview ? { visual_review: true } : {}),
      ...(selection ? { exam_selection: selection } : {}),
      ...(isLive && resolvedHubModel ? { model: resolvedHubModel } : {}),
      ...(isLive && params.turnEffort ? { reasoning_effort: params.turnEffort } : {}),
      ...(isLive ? { response_format: "v4" as const } : {}),
      ...(isLive && effectiveRetrievalStrategy !== "auto"
        ? { retrieval_strategy: effectiveRetrievalStrategy }
        : {}),
      ...(params.turnIntent && params.turnIntent !== "auto"
        ? { turn_intent: params.turnIntent }
        : {}),
      ...(isLive && params.visualStyle && params.visualStyle !== "auto"
        ? { visual_style: params.visualStyle }
        : {}),
      ...(params.activeSkillIds && params.activeSkillIds.length > 0
        ? { active_skill_ids: params.activeSkillIds }
        : {}),
      ...(params.turnMode !== "free" && params.pinSourceIds && params.pinSourceIds.length > 0
        ? { pin_source_ids: [...params.pinSourceIds] }
        : {}),
      ...(params.attachmentIds && params.attachmentIds.length > 0
        ? { attachment_ids: [...params.attachmentIds] }
        : {}),
      ...(isLive &&
      params.generationParams &&
      (params.generationParams.preset !== "balanced" ||
        params.generationParams.max_tokens != null)
        ? { generation_params: params.generationParams }
        : {}),
    }

    // Keep unresolved submissions across reloads. A confirmed terminal event frees the ID.
    const receipt = "sn.turn:" + targetNb + ":" + targetConv
    const signature = JSON.stringify({...input, run_id: undefined})
    try {
      const store = storage("sessionStorage")
      const previous = JSON.parse(store.getItem(receipt) ?? "null")
      if (previous?.signature === signature) {
        if (window.confirm("上次相同提问未确认。确定重试原提问，不重复写入。取消可选择新提问。")) {
          runId = input.run_id = previous.runId
        } else if (!window.confirm("作为新提问发送？若上次已成功，将新增一轮。")) return
      } else if (previous && !window.confirm("上次提问未确认。确定放弃原重试记录，作为新提问发送？")) return
      store.setItem(receipt, JSON.stringify({runId,signature}))
    } catch {
      setComposerError("无法保存本次提问编号，请先允许本标签页存储。")
      return
    }
    function settleReceipt() {
      try {
        const store = storage("sessionStorage")
        if (JSON.parse(store.getItem(receipt) ?? "null")?.runId === runId) store.removeItem(receipt)
      } catch { /* a received answer must remain visible even if storage became unavailable */ }
    }

    setVisualConsent(null)
    if (params.webTarget && web.duration === "once" && params.webTarget === web.source.target) {
      setWebConsent(null)
    }
    onActiveTurnPromoted?.()

    cancelPendingStreamFlush()
    turnAbortRef.current?.abort()
    const controller = new AbortController()
    turnAbortRef.current = controller
    activeScopeRef.current = {
      notebookId: targetNb,
      conversationId: targetConv,
      activeRunId: runId,
    }

    const isRunCurrent = () =>
      !controller.signal.aborted &&
      turnAbortRef.current === controller &&
      activeScopeRef.current.notebookId === targetNb &&
      activeScopeRef.current.conversationId === targetConv &&
      activeScopeRef.current.activeRunId === runId

    setComposerError(null)
    setOpenMenu(null)
    setActiveTurn({
      runId,
      input,
      retrySnapshot,
      sourceNames,
      status: "running",
      stageText: "正在连接…",
      thinkingText: "",
      streamingText: "",
      retryable: false,
      cancelling: false,
    })

    void startConversationTurn({
      notebookId: targetNb,
      conversationId: targetConv,
      input,
      signal: controller.signal,
      onReconnecting: () => {
        if (!isRunCurrent()) return
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? {
                ...prev,
                stageText: "连接波动，正在重新确认本次回答状态…",
              }
            : prev,
        )
      },
      onEvent: (evt) => {
        if (!isRunCurrent()) return
        if (evt.event === "status") {
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? {
                  ...prev,
                  stageText: stageToLabel(
                    evt.data.stage,
                    Boolean(input.visual_review),
                  ),
                }
              : prev,
          )
          return
        }
        if (evt.event === "delta" || evt.event === "thinking") {
          if (!evt.data.text) return
          if (evt.event === "delta") {
            pendingStreamDeltaRef.current += evt.data.text
          } else {
            pendingThinkingDeltaRef.current += evt.data.text
          }
          if (streamRafRef.current === null) {
            const flushDelta = () => {
              streamRafRef.current = null
              const textChunk = pendingStreamDeltaRef.current
              const thinkChunk = pendingThinkingDeltaRef.current
              if ((!textChunk && !thinkChunk) || !isRunCurrent()) return
              pendingStreamDeltaRef.current = ""
              pendingThinkingDeltaRef.current = ""
              setActiveTurn((prev) => {
                if (!prev || prev.runId !== runId) return prev
                const nextStream = textChunk ? prev.streamingText + textChunk : prev.streamingText
                const nextThink = thinkChunk
                  ? (prev.thinkingText + thinkChunk).slice(-24000)
                  : prev.thinkingText
                const nextStage =
                  nextStream.length > 0
                    ? "正在流式生成…"
                    : nextThink.length > 0
                      ? "正在深度思考…"
                      : prev.stageText
                return {
                  ...prev,
                  stageText: nextStage,
                  thinkingText: nextThink,
                  streamingText: nextStream,
                }
              })
            }
            if (
              typeof window !== "undefined" &&
              typeof window.requestAnimationFrame === "function"
            ) {
              streamRafRef.current = window.requestAnimationFrame(flushDelta)
            } else {
              flushDelta()
            }
          }
          return
        }
        settleReceipt()
        if (evt.event === "completed") {
          cancelPendingStreamFlush()
          activeScopeRef.current.activeRunId = null
          const [userMsg, assistantMsg] = evt.data.messages
          setProvenanceByMsgId((prev) => ({
            ...prev,
            [userMsg.id]: { mode: input.mode, sourceNames },
          }))
          setState((prev) => {
            if (prev.notebookId !== targetNb || prev.conversationId !== targetConv) {
              return prev
            }
            return {
              ...prev,
              loading: false,
              error: null,
              messages: mergeHistoryMessages(
                prev.messages,
                [userMsg, assistantMsg],
                targetConv,
              ),
            }
          })
          setActiveTurn(null)
          // Retrying an earlier turn must not discard a later, unsent draft.
          if (params.submittedDraft !== undefined) {
            setQuestionInput((current) => current === params.submittedDraft ? "" : current)
          }
          if (params.attachmentIds?.length) {
            changeItems(pendingAttachments.filter(item => !params.attachmentIds?.includes(item.id)))
          }
          if (params.examSelection === examSelection) setExamDraft(null)
          setComposerError(null)
          setCompactNotice(null)
          refreshContextUsage(targetNb, targetConv)
          onConversationUpdatedRef.current?.()
          if (shouldAutoNameOnComplete) {
            const autoTitle = deriveAutoConversationTitle(input.question)
            if (autoTitle && autoTitle !== DEFAULT_UNTITLED_CONVERSATION) {
              void updateConversation(targetNb, targetConv, { title: autoTitle })
                .then((updated) => {
                  if (
                    activeScopeRef.current.notebookId === targetNb &&
                    activeScopeRef.current.conversationId === targetConv
                  ) {
                    setLocalTitle(updated.title)
                    setTitleDraft(updated.title)
                  }
                  onConversationRenamedRef.current?.(updated)
                  onConversationUpdatedRef.current?.()
                })
                .catch(() => {
                  // Auto-naming is best-effort and never blocks conversation completion
                })
            }
          }
          return
        }
        if (evt.event === "error") {
          cancelPendingStreamFlush()
          activeScopeRef.current.activeRunId = null
          if (evt.data.code === "provider_authorization_required") {
            setResponsesAvailable(false)
            setVisualConsent(null)
          }
          if (evt.data.code === "source_not_ready") {
            void refreshCourseSources(targetNb)
          }
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? {
                  ...prev,
                  status: "error",
                  stageText: "回答未能完成",
                  errorCode: evt.data.code,
                  errorMessage: formatTurnError(evt.data.code, evt.data.message),
                  retryable: evt.data.retryable,
                  cancelling: false,
                }
              : prev,
          )
          return
        }
        if (evt.event === "cancelled") {
          cancelPendingStreamFlush()
          activeScopeRef.current.activeRunId = null
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? {
                  ...prev,
                  status: "cancelled",
                  stageText: "已停止本次回答",
                  errorMessage: undefined,
                  retryable: true,
                  cancelling: false,
                }
              : prev,
          )
        }
      },
    })
      .then((res) => {
        if (!isRunCurrent()) return
        if (res.outcome === "still_running") {
          activeScopeRef.current.activeRunId = null
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? {
                  ...prev,
                  status: "still_running",
                  stageText: "原回答仍在后台处理中，请稍候或点击「刷新」查看历史。",
                  retryable: false,
                  cancelling: false,
                }
              : prev,
          )
        }
      })
      .catch((error: unknown) => {
        if (
          isAbortLike(error, controller.signal) ||
          activeScopeRef.current.notebookId !== targetNb ||
          activeScopeRef.current.conversationId !== targetConv ||
          activeScopeRef.current.activeRunId !== runId
        ) {
          return
        }
        activeScopeRef.current.activeRunId = null
        const errCode =
          error instanceof JournalApiError || error instanceof TurnTransportError
            ? error.code
            : "request_failed"
        const status = (error as {status?:number})?.status
        if (status && status >= 400 && status < 500 && status !== 409) settleReceipt()
        const errMsg = formatErrorMessage(error, "提问失败，请重试。")
        if (errCode === "source_not_ready") {
          void refreshCourseSources(targetNb)
        }
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? {
                ...prev,
                status: "error",
                stageText: "请求未能完成",
                errorCode: errCode,
                errorMessage: formatTurnError(errCode, errMsg),
                retryable:
                  error instanceof TurnTransportError
                    ? error.retryable
                    : errCode !== "web_search_changed" && !NON_RETRYABLE_VISUAL_ERROR_CODES.has(errCode),
                cancelling: false,
              }
            : prev,
        )
      })
      .finally(() => {
        if (turnAbortRef.current === controller) {
          turnAbortRef.current = null
        }
      })
  }

  const followup = useMemo(() => {
    if (!followupSuggestionEnabled || activeTurn || effective.loading || effective.error) return null
    const last = effective.messages[effective.messages.length - 1]
    if (!last || last.role !== "assistant" || last.id === dismissedFollowupId) return null
    const parsed = parseHistoryMessageContent(last.content_json)
    if (parsed.kind === "v4" || parsed.kind === "v3" || parsed.kind === "v2") {
      const candidate = parsed.answer.suggested_followup?.trim()
      return candidate ? { messageId: last.id, text: candidate } : null
    }
    return null
  }, [activeTurn, dismissedFollowupId, effective, followupSuggestionEnabled])

  function handleSubmitQuestion(
    event?: React.FormEvent<HTMLFormElement>,
    overrideQuestion?: string,
    extra?: { pinSourceIds?: string[]; extraSources?: SelectedSourceRef[] },
  ) {
    event?.preventDefault()
    if (photos || attachMenu || !notebookId || !conversationId || isRunningTurn) return

    if (turnAbortRef.current || attachmentOp.current || sendBlockedByAttachments || staleWebConsent) return
    if (mode === "sources_only" && choice.native) {
      setComposerError(choice.reason)
      return
    }

    if (overrideQuestion !== undefined && webEnabled) {
      setComposerError("快捷追问不会自动联网，请关闭联网或在输入框确认要搜索的问题。")
      return
    }
    if (overrideQuestion !== undefined && (pendingAttachments.length || examSelection)) {
      setComposerError("输入框已有附件或试题，请先发送或移除，再使用快捷提问。")
      composerInputRef.current?.focus()
      return
    }
    const rawInput = overrideQuestion ?? questionInput

    const trimmed = rawInput.trim()
    if (trimmed === "/compact" || trimmed.startsWith("/compact ")) {
      const customNote = trimmed.slice("/compact".length).trim() || undefined
      void handleCompactContext(1, customNote, rawInput)
      return
    }

    const hasAttachments = pendingAttachments.length > 0
    const effectiveRaw =
      rawInput.trim() ||
      (hasAttachments
        ? pendingAttachments.some((a) => a.kind === "image")
          ? "请帮我仔细分析并解答附带图片中的题目。"
          : "请结合附带文档为我解答。"
        : "")

    const qCheck = validateQuestionText(effectiveRaw)
    if (!qCheck.ok) {
      setComposerError(qCheck.message)
      return
    }

    if (composerLoading) {
      setComposerError(COMPOSER_LOADING)
      return
    }
    const turnMode = examSelection && mode === "sources_only" ? "mixed" : mode
    if (turnMode === "sources_only" && selectedSources.length === 0 && !hasAttachments) {
      setComposerError(SOURCE_REQUIRED)
      return
    }

    if (needsHubReload) {
      setComposerError("模型平台列表读取失败，请刷新页面后重试。")
      return
    }
    if (recipientUnavailable) {
      setComposerError(hasLiveProvider
        ? "原模型不可用，请重新选择平台和模型后发送。"
        : "尚未配置可用的 AI 模型，请先点击右上角「设置 → 模型与厂商」启用模型。")
      return
    }

    if (provider === "responses" && (!activeModelSlug ||
        (pendingAttachments.some(a => a.kind === "image") && !activeModelEntry))) {
      setComposerError("无法确认订阅型号，请刷新目录并重新选择。")
      return
    }
    const hasExplicitEffort = selectedEffort !== null || convDefaultEffort !== null
    if (
      provider === "responses" &&
      modelCatalog?.available &&
      activeModelSlug &&
      !activeModelEntry
    ) {
      setComposerError(`所选模型「${activeModelSlug}」当前不可用，请刷新目录并重新选择。`)
      return
    }

    const turnLearningAids: LearningAidRequest | undefined =
      manualAidTriggers.size > 0
        ? { requested: Array.from(manualAidTriggers), auto: [] }
        : undefined

    const effectiveSourcesSnapshot =
      extra?.extraSources && extra.extraSources.length > 0
        ? [
            ...selectedSources,
            ...extra.extraSources.filter(
              (es) => !selectedSources.some((cur) => cur.id === es.id),
            ),
          ]
        : selectedSources

    const turnAttachmentIds = pendingAttachments.map((a) => a.id)
    if (webEnabled && !rawInput.trim()) {
      setComposerError("请填写本轮搜索问题，附件内容不会作为查询词。")
      return
    }
    executeTurn({
      recipients: displayedRecipients,
      questionText: qCheck.value,
      webTarget: webEnabled ? web.source.target : undefined,
      webNotice: webEnabled ? web.source.notice : undefined,
      submittedDraft: overrideQuestion === undefined ? questionInput : undefined,
      turnMode,
      turnProvider: provider,
      sourcesSnapshot: effectiveSourcesSnapshot,
      learningAids: turnLearningAids,
      visualReview: visualReviewEnabled && !extra?.extraSources?.length,
      examSelection,
      turnModel: provider === "hub" ? activeHubModelEntry?.id ?? null : activeModelSlug,
      turnEffort: hasExplicitEffort ? (provider === "hub" ? hubEffort : activeEffortValue) : null,
      turnRichReply: true,
      turnIntent,
      visualStyle: visualStyleOverride,
      activeSkillIds: turnExtraSkillIds,
      pinSourceIds: extra?.pinSourceIds,
      attachmentIds: turnAttachmentIds,
      generationParams: turnGenParams,
      retrievalStrategy,
    })
    if (turnIntent !== "auto") {
      setTurnIntent("auto")
    }
    if (manualAidTriggers.size > 0) {
      setManualAidTriggers(new Set())
    }
  }

  async function handleStopTurn() {
    if (!activeTurn || activeTurn.status !== "running" || activeTurn.cancelling) {
      return
    }
    const targetNb = notebookId
    const targetConv = conversationId
    const runId = activeTurn.runId

    setActiveTurn((prev) =>
      prev && prev.runId === runId
        ? { ...prev, cancelling: true, stageText: "正在停止…" }
        : prev,
    )

    try {
      const result = await cancelConversationTurn(targetNb, targetConv, runId)
      if (result.state === "cancelled") storage("sessionStorage").removeItem("sn.turn:" + targetNb + ":" + targetConv)
      if (
        activeScopeRef.current.notebookId !== targetNb ||
        activeScopeRef.current.conversationId !== targetConv ||
        activeScopeRef.current.activeRunId !== runId
      ) {
        return
      }
      if (result.state === "cancelled") {
        turnAbortRef.current?.abort()
        turnAbortRef.current = null
        activeScopeRef.current.activeRunId = null
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? {
                ...prev,
                status: "cancelled",
                stageText: "已停止本次回答",
                errorMessage: undefined,
                retryable: true,
                cancelling: false,
              }
            : prev,
        )
      } else if (result.state === "completed") {
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? { ...prev, cancelling: false, stageText: "正在同步已完成的结果…" }
            : prev,
        )
        setAttempt((n) => n + 1)
      }
    } catch (error: unknown) {
      if (
        activeScopeRef.current.notebookId !== targetNb ||
        activeScopeRef.current.conversationId !== targetConv ||
        activeScopeRef.current.activeRunId !== runId
      ) {
        return
      }
      const code = error instanceof JournalApiError ? error.code : undefined
      if (code === "turn_committing") {
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? {
                ...prev,
                cancelling: false,
                stageText: "回答正在保存中，即将完成…",
              }
            : prev,
        )
        return
      }
      if (code === "turn_not_found") {
        turnAbortRef.current?.abort()
        turnAbortRef.current = null
        activeScopeRef.current.activeRunId = null
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? {
                ...prev,
                status: "cancelled",
                stageText: "已停止本次回答",
                cancelling: false,
                retryable: true,
              }
            : prev,
        )
        return
      }
      setActiveTurn((prev) =>
        prev && prev.runId === runId
          ? {
              ...prev,
              cancelling: false,
              stageText: formatErrorMessage(error, "停止请求失败，可重试停止或刷新历史。"),
            }
          : prev,
      )
    }
  }

  function executeRegenerate(messageId: string, style: RegenerateStyle) {
    if (!notebookId || !conversationId || isRunningTurn || turnAbortRef.current) return
    if (recipientUnavailable || loadingProviders || (provider === "responses" && !activeModelSlug)) {
      setComposerError("无法确认原模型，请重新选择平台和模型。")
      return
    }
    const targetNb = notebookId
    const targetConv = conversationId
    const targetMessage = effective.messages.find((m) => m.id === messageId && m.role === "assistant")
    if (!targetMessage) return

    let pairedQuestion = ""
    const msgIdx = effective.messages.findIndex((m) => m.id === messageId)
    for (let idx = msgIdx - 1; idx >= 0; idx -= 1) {
      const prev = effective.messages[idx]
      if (prev?.role === "user") {
        pairedQuestion = "text" in prev.content_json ? String(prev.content_json.text ?? "") : ""
        break
      }
    }

    const runId = crypto.randomUUID() as string
    const resolvedHubProviderId =
      provider === "hub" ? activeHubProvider?.id ?? null : null
    const resolvedHubModel =
      provider === "hub"
        ? activeHubModelEntry?.id ?? activeHubModels[0]?.id ?? null
        : null
    const useProvider: ProviderName = hasLiveProvider ? provider : "offline"
    const isLive = useProvider === "responses" || useProvider === "hub"
    const resolvedEffort =
      provider === "hub" ? hubEffort : activeEffortValue

    const regenInput: RegenerateTurnInput = {
      recipients: displayedRecipients,
      run_id: runId,
      style,
      ...(isLive
        ? {
            provider: useProvider,
            ...(useProvider === "hub" && resolvedHubProviderId
              ? { provider_id: resolvedHubProviderId }
              : {}),
            ...(useProvider === "hub" && resolvedHubModel
              ? { model: resolvedHubModel }
              : useProvider === "responses" && activeModelSlug
                ? { model: activeModelSlug }
                : {}),
            ...(resolvedEffort ? { reasoning_effort: resolvedEffort } : {}),
            response_format: "v4" as const,
          }
        : {}),
    }

    const placeholderTurnInput: TurnInput = {
      run_id: runId,
      question: pairedQuestion || "重新生成回答",
      mode,
      selected_source_ids: [],
      provider: useProvider,
    }
    const placeholderRetrySnapshot: ExecuteTurnParams = {
      questionText: pairedQuestion || "重新生成回答",
      turnMode: mode,
      turnProvider: useProvider,
      sourcesSnapshot: [],
    }

    cancelPendingStreamFlush()
    const controller = new AbortController()
    turnAbortRef.current = controller
    activeScopeRef.current = {
      notebookId: targetNb,
      conversationId: targetConv,
      activeRunId: runId,
    }

    const isRunCurrent = () =>
      !controller.signal.aborted &&
      turnAbortRef.current === controller &&
      activeScopeRef.current.notebookId === targetNb &&
      activeScopeRef.current.conversationId === targetConv &&
      activeScopeRef.current.activeRunId === runId

    const styleTag = formatVersionStyleTag(style)
    setComposerError(null)
    setOpenMenu(null)
    setActiveTurn({
      runId,
      input: placeholderTurnInput,
      retrySnapshot: placeholderRetrySnapshot,
      sourceNames: [],
      status: "running",
      stageText: styleTag && style !== "retry" ? `正在按「${styleTag}」风格重新生成…` : "正在重新生成回答…",
      thinkingText: "",
      streamingText: "",
      retryable: false,
      cancelling: false,
      targetMessageId: messageId,
      regenerateStyle: style,
    })

    void regenerateConversationMessage({
      notebookId: targetNb,
      conversationId: targetConv,
      messageId,
      input: regenInput,
      signal: controller.signal,
      onReconnecting: () => {
        if (!isRunCurrent()) return
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? { ...prev, stageText: "连接波动，正在重新确认生成状态…" }
            : prev,
        )
      },
      onEvent: (evt) => {
        if (!isRunCurrent()) return
        if (evt.event === "status") {
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? { ...prev, stageText: stageToLabel(evt.data.stage, false) }
              : prev,
          )
          return
        }
        if (evt.event === "delta" || evt.event === "thinking") {
          if (!evt.data.text) return
          if (evt.event === "delta") {
            pendingStreamDeltaRef.current += evt.data.text
          } else {
            pendingThinkingDeltaRef.current += evt.data.text
          }
          if (streamRafRef.current === null) {
            const flushDelta = () => {
              streamRafRef.current = null
              const textChunk = pendingStreamDeltaRef.current
              const thinkChunk = pendingThinkingDeltaRef.current
              if ((!textChunk && !thinkChunk) || !isRunCurrent()) return
              pendingStreamDeltaRef.current = ""
              pendingThinkingDeltaRef.current = ""
              setActiveTurn((prev) => {
                if (!prev || prev.runId !== runId) return prev
                const nextStream = textChunk ? prev.streamingText + textChunk : prev.streamingText
                const nextThink = thinkChunk
                  ? (prev.thinkingText + thinkChunk).slice(-24000)
                  : prev.thinkingText
                const nextStage =
                  nextStream.length > 0
                    ? "正在流式生成…"
                    : nextThink.length > 0
                      ? "正在深度思考…"
                      : prev.stageText
                return {
                  ...prev,
                  stageText: nextStage,
                  thinkingText: nextThink,
                  streamingText: nextStream,
                }
              })
            }
            if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
              streamRafRef.current = window.requestAnimationFrame(flushDelta)
            } else {
              flushDelta()
            }
          }
          return
        }
        if (evt.event === "completed") {
          cancelPendingStreamFlush()
          activeScopeRef.current.activeRunId = null
          const [userMsg, assistantMsg] = evt.data.messages
          setState((prev) => {
            if (prev.notebookId !== targetNb || prev.conversationId !== targetConv) return prev
            return {
              ...prev,
              loading: false,
              error: null,
              messages: mergeHistoryMessages(prev.messages, [userMsg, assistantMsg], targetConv),
            }
          })
          setActiveTurn(null)
          setComposerError(null)
          refreshContextUsage(targetNb, targetConv)
          onConversationUpdatedRef.current?.()
          return
        }
        if (evt.event === "error") {
          cancelPendingStreamFlush()
          activeScopeRef.current.activeRunId = null
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? {
                  ...prev,
                  status: "error",
                  stageText: "重新生成未能完成",
                  errorCode: evt.data.code,
                  errorMessage: formatTurnError(evt.data.code, evt.data.message),
                  retryable: evt.data.retryable,
                  cancelling: false,
                }
              : prev,
          )
          return
        }
        if (evt.event === "cancelled") {
          cancelPendingStreamFlush()
          activeScopeRef.current.activeRunId = null
          setActiveTurn(null)
        }
      },
    })
      .then((res) => {
        if (!isRunCurrent()) return
        if (res.outcome === "still_running") {
          activeScopeRef.current.activeRunId = null
          setActiveTurn((prev) =>
            prev && prev.runId === runId
              ? {
                  ...prev,
                  status: "still_running",
                  stageText: "重新生成仍在后台处理中，请稍候或点击「刷新历史」。",
                  retryable: false,
                  cancelling: false,
                }
              : prev,
          )
        }
      })
      .catch((error: unknown) => {
        if (
          isAbortLike(error, controller.signal) ||
          activeScopeRef.current.notebookId !== targetNb ||
          activeScopeRef.current.conversationId !== targetConv ||
          activeScopeRef.current.activeRunId !== runId
        ) {
          return
        }
        activeScopeRef.current.activeRunId = null
        const errCode =
          error instanceof JournalApiError || error instanceof TurnTransportError
            ? error.code
            : "request_failed"
        const errMsg = formatErrorMessage(error, "重新生成失败，请重试。")
        setActiveTurn((prev) =>
          prev && prev.runId === runId
            ? {
                ...prev,
                status: "error",
                stageText: "重新生成未能完成",
                errorCode: errCode,
                errorMessage: formatTurnError(errCode, errMsg),
                retryable: error instanceof TurnTransportError ? error.retryable : true,
                cancelling: false,
              }
            : prev,
        )
      })
      .finally(() => {
        if (turnAbortRef.current === controller) {
          turnAbortRef.current = null
        }
      })
  }
  executeRegenerateRef.current = executeRegenerate

  function handleRetryTurn() {
    if (!activeTurn || isRunningTurn || turnAbortRef.current || sendBlockedByAttachments || composerLoading) return
    if (activeTurn.targetMessageId && activeTurn.regenerateStyle) {
      executeRegenerate(activeTurn.targetMessageId, activeTurn.regenerateStyle)
      return
    }
    if (!hasLiveProvider) {
      if (loadingProviders) {
        setComposerError("正在读取可用模型配置，请稍候片刻再点击重试。")
      } else {
        setComposerError("尚未配置可用的 AI 模型，请先点击右上角「设置 → 模型与厂商」启用模型。")
      }
      return
    }
    // Replay the exact immutable submission snapshot captured when the failed turn was originally
    // sent so later composer edits (e.g. changing sources/mode in the draft bar) NEVER mutate
    // retrying a failed historical turn.
    const snap = activeTurn.retrySnapshot
    if (mode === "sources_only" && snap.turnMode !== mode) {
      setComposerError("已切换为仅限资料，请在当前模式重新发送。")
      return
    }
    if (snap.webTarget && (mode !== snap.turnMode ||
        !choice.sources.some(item => item.target === snap.webTarget) ||
        (webEnabled && web.source.target !== snap.webTarget))) {
      setComposerError("原联网配置、接收方或模式已变化，请重新选择后发送。")
      return
    }
    const validOriginalSources =
      snap.turnMode === "free"
        ? []
        : snap.sourcesSnapshot.filter((s) => readySourceMap.has(s.id))
    if (snap.visualReview && snap.sourcesSnapshot.some(
      (s) => readySourceMap.get(s.id)?.version !== s.version,
    )) {
      setComposerError("原请求的资料已变化，请重新选择资料并确认是否查看课件原图。")
      return
    }
    const retryAttachmentIds = snap.attachmentIds ?? activeTurn.input.attachment_ids ?? []
    if (
      snap.turnMode === "sources_only" &&
      validOriginalSources.length === 0 &&
      retryAttachmentIds.length === 0
    ) {
      setComposerError("原请求所选资料已不可用，请重新选择资料后发起新提问。")
      return
    }
    executeTurn({
      ...snap,
      sourcesSnapshot: validOriginalSources,
      attachmentIds: retryAttachmentIds,
    })
  }

  const ghost = !composing && !questionInput && !pendingAttachments.length && !examSelection &&
    !sendBlockedByAttachments && !composerLoading ? followup : null

  function completeFollowup() {
    const input = composerInputRef.current
    if (!input || !ghost || input.value || attachmentOp.current) return
    setQuestionInput(ghost.text)
    setComposerError(null)
    input.focus()
    requestAnimationFrame(() => {
      if (input === composerInputRef.current && input.value === ghost.text) {
        input.setSelectionRange(input.value.length, input.value.length)
      }
    })
  }

  function handleTextareaKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (composing || event.nativeEvent.isComposing || event.keyCode === 229 || event.defaultPrevented) return
    if (ghost && !openMenu && event.key === "Escape") {
      event.preventDefault()
      setDismissedFollowupId(ghost.messageId)
    } else if (ghost && !openMenu && event.key === "Tab" && !event.shiftKey &&
        !event.ctrlKey && !event.altKey && !event.metaKey) {
      event.preventDefault()
      completeFollowup()
    } else if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault()
      if (!event.repeat && !openMenu) handleSubmitQuestion()
    }
  }

  const questionLength = unicodeLength(questionInput.trim())
  const needsSourceForCurrentMode =
    mode === "sources_only" && selectedSources.length === 0
  useEffect(() => {
    if (!needsSourceForCurrentMode || pendingAttachments.length || examSelection) {
      setComposerError(previous => previous === SOURCE_REQUIRED ? null : previous)
    }
  }, [needsSourceForCurrentMode, pendingAttachments.length, examSelection])
  const reviewSources = useMemo(
    () => selectedSources.filter((src) => /\.(pptx|docx)$/i.test(src.filename)),
    [selectedSources],
  )
  const canViewCourseImages = !recipientUnavailable && mode !== "free" && (
    provider === "hub"
      ? Boolean(activeHubModelEntry?.supports_vision || activeHubModelEntry?.input_modalities?.includes("image"))
      : provider === "responses" && Boolean(
          attachmentRecipients?.responses_visual_review_available ??
          (attachmentRecipients?.visual_review_available && !attachmentRecipients?.hub_vision_available),
        ) && (!subscriptionModel || activeModelEntry?.supports_vision === true)
  )
  const showVisualReviewOption = canViewCourseImages && reviewSources.length > 0
  // Consent belongs to the displayed files and recipient for one submission only.
  const visualScope = showVisualReviewOption
    ? JSON.stringify([
        notebookId, conversationId, mode, provider,
        provider === "hub"
          ? [activeHubProvider?.id, activeHubModelEntry?.id]
          : [activeModelSlug, subscriptionModel],
        reviewSources.map(({ id, version, filename }) => [id, version, filename]),
      ])
    : null
  const visualReviewEnabled = visualConsent !== null && visualConsent === visualScope
  useEffect(() => {
    if (visualConsent !== null && visualConsent !== visualScope) setVisualConsent(null)
  }, [visualConsent, visualScope])
  const standaloneImages = canViewCourseImages && !visualReviewEnabled
    ? selectedSources.filter(src => readySourceMap.get(src.id)?.kind === "image")
    : []
  const backup = !webEnabled && !choice.native ? attachmentRecipients?.attachment_chat_backup : null
  const needsImageHelper = provider === "hub"
    ? !activeHubModelEntry?.supports_vision && !activeHubModelEntry?.input_modalities?.includes("image")
    : activeModelEntry?.supports_vision === false
  const imageHelper = attachmentRecipients?.attachment_vision_helper
  const displayedRecipients: TurnInput["recipients"] = {
    primary: provider === "hub" ? activeHubProvider?.recipient_revision ?? "" : "responses",
    vision: imageHelper ?? null,
    backup: backup ?? null,
  }
  const imageBackupNotice = backup
    ? `${provider === "responses" ? "限流或超时" : "失败"}时可能转交备用模型「${backup.provider_name} · ${backup.model}」。`
    : ""
  const visualReviewConsentText = visualReviewEnabled
    ? (provider === "responses" && !subscriptionModel
        ? "本轮由订阅配置的视觉模型回答。"
        : "") +
      "将从「" + reviewSources.map((src) => src.filename).join("、") +
      "」发送与问题匹配的课件原图（最多 2 张，仅本次发送）。"
    : null
  const hasPendingImageAttachment = pendingAttachments.some((a) => a.kind === "image")
  const hasBackupNoticeBanner = !recipientUnavailable && Boolean(backup || (needsImageHelper && hasPendingImageAttachment))
  const isPersistentBackupNotice =
    (hasPendingImageAttachment && (needsImageHelper || Boolean(backup && imageHelper))) ||
    Boolean(visualReviewConsentText)
  const backupNoticeTriggerKey = [
    conversationId ?? "",
    provider,
    provider === "hub"
      ? `${activeHubProvider?.id ?? ""}:${activeHubModelEntry?.id ?? ""}`
      : `${activeModelSlug}:${subscriptionModel ?? ""}`,
    webEnabled ? "web:1" : "web:0",
    backup ? `${backup.provider_name}:${backup.model}:${backup.revision ?? ""}` : "backup:none",
  ].join("|")
  const backupNoticeState = useBackupNoticeAutoDismiss({
    active: hasBackupNoticeBanner,
    persistent: isPersistentBackupNotice,
    triggerKey: backupNoticeTriggerKey,
  })
  const showBackupPeekButton = !recipientUnavailable && Boolean(backup) && backupNoticeState.dismissed

  useEffect(() => {
    if (openMenu !== "model") {
      setHubModelSearch("")
      setPickerCampOverride(null)
    }
    if (!openMenu) return
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (composerRef.current && target && (!composerRef.current.contains(target) ||
          (openMenu === "web" && !composerRef.current.querySelector(".sn-web-toggle")?.contains(target)))) {
        setOpenMenu(null)
      }
    }
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpenMenu(null)
      }
    }
    document.addEventListener("pointerdown", handlePointerDown)
    document.addEventListener("keydown", handleKeyDown)
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown)
      document.removeEventListener("keydown", handleKeyDown)
    }
  }, [openMenu])

  useLayoutEffect(() => {
    const el = composerInputRef.current
    if (!el) return
    el.style.height = "auto"
    const nextHeight = Math.min(160, Math.max(navigation?.mobile?28:44, el.scrollHeight))
    el.style.height = `${nextHeight}px`
  }, [questionInput,navigation?.mobile])

  const modeShortLabel = getTurnModeLabel(mode)
  const modelTriggerLabel = useMemo(() => {
    if (composerLoading) return "正在读取模型…"
    if (needsHubReload) return "模型平台读取失败"
    if (!hasLiveProvider) return "未配置模型"
    if (recipientUnavailable) return "模型不可用，请重新选择"
    if (provider === "hub") {
      return composerModelLabel(activeHubModelEntry?.display_name || activeHubModelEntry?.id || "模型厂商", hubEffort)
    }
    return composerModelLabel(activeModelEntry?.display_name || activeModelSlug || "订阅回答", activeEffortValue)
  }, [activeEffortValue, activeHubModelEntry, activeHubProvider, activeModelEntry, activeModelSlug, composerLoading, hasLiveProvider, hubEffort, needsHubReload, provider, recipientUnavailable])

  const hasActiveTools =
    manualAidTriggers.size > 0 ||
    turnIntent !== "auto" ||
    visualStyleOverride !== "auto" ||
    turnExtraSkillIds.length > 0

  const hasComposerChips =
    (mode !== "free" && selectedSources.length > 0) ||
    visualReviewEnabled ||
    manualAidTriggers.size > 0 ||
    turnIntent !== "auto" ||
    visualStyleOverride !== "auto" ||
    turnExtraSkillIds.length > 0

  const modelTriggerIdentity = useMemo(() => {
    if (composerLoading || needsHubReload || !hasLiveProvider || recipientUnavailable) return null
    if (provider === "responses") return { label: "订阅", kind: "sub" as const }
    if (provider === "hub" && activeHubProvider) {
      if (activeHubProvider.protocol === "local_cli") return { label: "CLI", kind: "cli" as const }
      if (isSubscriptionOrCliProvider(activeHubProvider)) return { label: "套餐", kind: "plan" as const }
    }
    return null
  }, [activeHubProvider, composerLoading, hasLiveProvider, needsHubReload, provider, recipientUnavailable])

  const selectHubProviderInPicker = useCallback((target: ProviderConfig) => {
    const enabledTextModels = target.models.filter((m) => isProviderChatModel(target, m))
    const slotted =
      hubChatSlotProviderId === target.id && hubChatSlotModelId
        ? enabledTextModels.find((m) => m.id === hubChatSlotModelId)
        : null
    const firstModel = slotted?.id ?? enabledTextModels[0]?.id ?? null
    userTouchedProviderRef.current = true
    userTouchedModelRef.current = true
    setPickerCampOverride(null)
    setExplicitSubscription(false)
    setPreferredProvider("hub")
    setDraftChannel(undefined)
    setDraftRevision(undefined)
    setUnconfirmedDraft(false)
    setSelectedHubProviderId(target.id)
    setSelectedModel(firstModel)
    setSelectedEffort(null)
    setComposerError(null)
    setHubModelSearch("")
    persistGlobalProviderModel({
      default_provider: "hub",
      default_provider_id: target.id,
      default_model: firstModel ?? "",
      default_reasoning_effort: "",
    })
  }, [hubChatSlotModelId, hubChatSlotProviderId, persistGlobalProviderModel])

  const selectCodexSubscriptionInPicker = useCallback(() => {
    userTouchedProviderRef.current = true
    setPickerCampOverride(null)
    setExplicitSubscription(true)
    setPreferredProvider("responses")
    if (provider !== "responses") {
      setDraftChannel(undefined)
      userTouchedModelRef.current = true
      setSelectedModel(null)
      setSelectedEffort(null)
    }
    setHubModelSearch("")
    setComposerError(null)
    persistGlobalProviderModel({
      default_provider: "responses",
    })
  }, [persistGlobalProviderModel, provider])

  const handleSwitchModelCamp = useCallback((nextCamp: ModelCamp) => {
    setHubModelSearch("")
    setComposerError(null)
    if (nextCamp === "subscription_cli") {
      if (activeCamp === "subscription_cli") {
        setPickerCampOverride(null)
        return
      }
      const lastSub = lastSubSelectionRef.current
      if (lastSub?.kind === "hub") {
        const prev = subscriptionHubProviders.find((p) => p.id === lastSub.providerId)
        if (prev) {
          selectHubProviderInPicker(prev)
          return
        }
      } else if (lastSub?.kind === "responses" && responsesAvailable) {
        selectCodexSubscriptionInPicker()
        return
      }
      if (responsesAvailable) {
        selectCodexSubscriptionInPicker()
        return
      }
      if (subscriptionHubProviders.length > 0) {
        const target =
          subscriptionHubProviders.find((p) => p.id === hubChatSlotProviderId) ??
          subscriptionHubProviders[0]
        selectHubProviderInPicker(target)
        return
      }
      setPickerCampOverride("subscription_cli")
      return
    }

    if (activeCamp === "api") {
      setPickerCampOverride(null)
      return
    }
    if (lastApiProviderIdRef.current) {
      const prev = apiHubProviders.find((p) => p.id === lastApiProviderIdRef.current)
      if (prev) {
        selectHubProviderInPicker(prev)
        return
      }
    }
    if (apiHubProviders.length > 0) {
      const target =
        apiHubProviders.find((p) => p.id === hubChatSlotProviderId) ??
        apiHubProviders[0]
      selectHubProviderInPicker(target)
      return
    }
    setPickerCampOverride("api")
  }, [
    activeCamp,
    apiHubProviders,
    hubChatSlotProviderId,
    responsesAvailable,
    selectCodexSubscriptionInPicker,
    selectHubProviderInPicker,
    subscriptionHubProviders,
  ])

  const modelButton = (
    <button
      type="button"
      data-testid="composer-model-trigger"
      className={`sn-composer-pill-btn sn-composer-model-btn${
        openMenu === "model" ? " is-open" : ""
      }`}
      aria-label="回答通道与模型设置"
      aria-expanded={openMenu === "model"}
      aria-controls={modelMenuId}
      disabled={isRunningTurn}
      title={provider === "hub" && activeHubModelEntry
        ? [
            activeHubProvider?.protocol === "local_cli"
              ? "本机 CLI"
              : activeHubProvider && isSubscriptionOrCliProvider(activeHubProvider)
                ? "订阅套餐"
                : null,
            activeHubProvider?.name,
            activeHubModelEntry.id,
          ].filter(Boolean).join(" · ")
        : provider === "responses" && activeModelSlug ? "Codex 官方订阅 · " + activeModelSlug
        : "切换模型厂商或订阅回答，选择模型与推理强度"}
      onClick={() =>
        setOpenMenu((prev) => (prev === "model" ? null : "model"))
      }
    >
      <ProviderBrandIcon
        presetId={
          provider === "hub"
            ? activeHubProvider?.preset_id
            : provider === "responses"
              ? "codex_siwc"
              : "offline"
        }
        protocol={provider === "hub" ? activeHubProvider?.protocol : undefined}
        vendor={provider === "hub" ? activeHubModelEntry?.vendor : undefined}
        modelId={provider === "hub" ? activeHubModelEntry?.id : undefined}
        size={14}
      />
      <span className="sn-composer-model-label">{modelTriggerLabel}</span>
      {modelTriggerIdentity && (
        <span
          className={`sn-composer-model-badge is-${modelTriggerIdentity.kind}`}
          data-testid="composer-model-identity"
        >
          {modelTriggerIdentity.label}
        </span>
      )}
      <IconChevronDown size={13} />
    </button>
  )

  handleSubmitQuestionRef.current = handleSubmitQuestion
  handleInsertFollowUpRef.current = handleInsertFollowUp
  isRunningTurnRef.current = isRunningTurn
  handleBranchReplyRef.current = handleBranchReply

  return (
    <section
      className="sn-journal sn-journal-thread-only"
      aria-label={`会话：${conversationTitle}`}
      data-conversation-id={conversationId}
    >
      {navigation?.referenceHost && createPortal(
        <section className="sn-thread-references" aria-label="本轮参考">
          <h3>本轮参考</h3>
          {mode !== "free" && selectedSources.map(src => (
            <button key={src.id} title={src.filename} onClick={() => navigation.openSource(src.id)}>
              <FileText size={15}/><span>{src.filename}</span>
            </button>
          ))}
          <button disabled={isRunningTurn} onClick={() => setOpenMenu("sources")}>
            <Plus size={15}/>{mode === "free" ? "调整回答依据" : "管理参考资料"}
          </button>
        </section>, navigation.referenceHost)}
      <div className="sn-journal-toolbar sn-thread-head">
        {navigation?.mobile && <button className="sn-icon-btn" type="button" aria-label="会话列表" onClick={onOpenHub}><Menu size={19}/></button>}
        <div className="sn-thread-title">
          <div className="sn-journal-toolbar-group">
          {editingTitle ? (
            <form
              className="sn-journal-title-edit-form"
              onSubmit={(event) => {
                event.preventDefault()
                void commitInlineTitleRename()
              }}
            >
              <input
                ref={titleInputRef}
                type="text"
                className="sn-journal-title-edit-input"
                aria-label="重命名会话标题"
                maxLength={120}
                value={titleDraft}
                disabled={savingTitle}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={() => void commitInlineTitleRename()}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.preventDefault()
                    setTitleDraft(localTitle)
                    setEditingTitle(false)
                  }
                }}
              />
            </form>
          ) : (
            <button
              type="button"
              className="sn-journal-title-btn"
              aria-label={`重命名会话：${localTitle}`}
              title="点击重命名当前会话"
              disabled={savingTitle}
              onClick={() => {
                setTitleDraft(localTitle)
                setEditingTitle(true)
                window.requestAnimationFrame(() => {
                  titleInputRef.current?.focus()
                  titleInputRef.current?.select()
                })
              }}
            >
              <span className="sn-journal-title-text">{localTitle}</span>
              <IconEdit size={13} className="sn-journal-title-edit-icon" />
            </button>
          )}
          {isRunningTurn && (
            <span className="sn-journal-status">{activeTurn.stageText}</span>
          )}
          </div>
        </div>
        <div className="sn-thread-actions">
          {!navigation?.mobile && onOpenHub && (
            <button
              type="button"
              className="sn-journal-btn sn-journal-all-conversations"
              title="在左侧展开并查看课程会话列表"
              onClick={onOpenHub}
            >
              <MessagesSquare size={16}/><span className="sn-sr-only">会话列表</span>
            </button>
          )}
          {navigation && <button type="button" className="sn-icon-btn" aria-label="新建对话" title="新建对话"
            disabled={navigation.creating} onClick={navigation.create}><SquarePen size={17}/></button>}
          {!navigation?.mobile && <button type="button" className="sn-icon-btn" aria-label="更多对话操作" title="更多对话操作"
            aria-expanded={threadActions} onClick={() => setThreadActions(true)}><MoreHorizontal size={18}/></button>}
        </div>
      </div>
        {threadActions && <ChatSheet dismiss={() => setThreadActions(false)} className="sn-thread-menu" aria-label="更多对话操作">
          <div className="sn-composer-popover-head">对话操作
            <button className="sn-icon-btn" aria-label="关闭对话操作" onClick={() => setThreadActions(false)}>×</button>
          </div>
          {updatedAt && <small>更新于 {formatTimestamp(updatedAt)}</small>}
          {navigation?.mobile && navigation.tabControl!=="omit" && <button className="sn-journal-btn" onClick={() => {
            setThreadActions(false)
            navigation.showWorkspace()
          }}>{navigation.tabControl==="show"?"显示标签":navigation.tabControl==="hide"?"隐藏标签":"显示或收起工作区标签"}</button>}
          {completedTurns.length > 0 && (
            <>
              <button
                type="button"
                className={`sn-journal-btn${selectMode ? " is-active" : ""}`}
                data-testid="conv-multi-select-toggle"
                title="多选问答轮次，批量存入笔记或导出 Markdown"
                onClick={() => {
                  setThreadActions(false)
                  setSelectMode((prev) => {
                    const next = !prev
                    if (!next) setSelectedTurnIds(new Set())
                    return next
                  })
                }}
              >
                <ListChecks size={15}/>{selectMode ? `退出多选（${selectedTurnIds.size}）` : "多选"}
              </button>
              <button
                type="button"
                className="sn-journal-btn"
                data-testid="conv-export-md-btn"
                title="导出整段对话或所选轮次为 Markdown / Obsidian 资产包"
                onClick={() => {
                  setThreadActions(false)
                  setExportInitialIds(
                    selectMode && selectedTurnIds.size > 0
                      ? Array.from(selectedTurnIds)
                      : undefined,
                  )
                  setExportDialogOpen(true)
                }}
              >
                <Download size={15}/>导出
              </button>
            </>
          )}
          <button
            type="button"
            className="sn-journal-btn"
            disabled={effective.loading}
            onClick={() => { setThreadActions(false); sync.refresh() }}
          >
            <IconRefresh size={13} />
            <span>刷新同步</span>
          </button>
        </ChatSheet>}

      <div className="sn-journal-messages-stage">
      <div
        ref={messagesScrollRef}
        className="sn-journal-messages-wrap"
        onScroll={(event) => {
          const box = event.currentTarget
          const gap = box.scrollHeight - box.scrollTop - box.clientHeight
          if (
            autoScrollUntilRef.current > performance.now() &&
            (box.scrollTop < prevScrollTopRef.current - 2 || gap <= 64)
          ) {
            autoScrollUntilRef.current = 0
          }
          prevScrollTopRef.current = box.scrollTop
          if (autoScrollUntilRef.current > performance.now()) {
            followingMessagesRef.current = true
            setScrolledUp((prev) => (prev ? false : prev))
            return
          }
          followingMessagesRef.current = gap <= 64
          setScrolledUp((prev) => nextScrollToBottomVisible(prev, gap))
        }}
      >
        {effective.loading && effective.messages.length === 0 ? (
          <HotPreview course={notebookId} resource={"conversations/"+conversationId+"/messages"}><div className="sn-journal-empty" role="status">
            <p>正在加载历史消息…</p>
          </div></HotPreview>
        ) : effective.error && effective.messages.length === 0 ? (
          <div className="sn-journal-empty">
            <div className="sn-journal-alert" role="alert">
              <span>{effective.error}</span>
              <button
                type="button"
                className="sn-journal-btn"
                onClick={() => setAttempt((n) => n + 1)}
              >
                重试
              </button>
            </div>
          </div>
        ) : effective.messages.length === 0 && !activeTurn ? (
          <div className="sn-journal-empty sn-thread-welcome">
            <MessagesSquare size={28} />
            <h2>这次想弄懂什么？</h2>
            <p>{mode === "free" ? "直接提问，或选择课程资料作为回答依据。" : "选好资料后提问，也可以上传一道题。"}</p>
            <div>
              <button className="sn-btn sn-btn-secondary" onClick={() => setOpenMenu("sources")}><BookOpen size={16}/>选择资料</button>
              <button className="sn-btn sn-btn-secondary" onClick={() => setOpenMenu("tools")}><Sparkles size={16}/>学习工具</button>
              {!hasLiveProvider && navigation && !composerLoading &&
                <button className="sn-btn sn-btn-secondary" onClick={navigation.manageModels}>配置模型</button>}
            </div>
          </div>
        ) : (
          <ol
            ref={messagesListRef}
            className="sn-journal-messages"
            aria-label="历史消息"
            onMouseUp={handleMessagesSelectionChange}
            onKeyUp={handleMessagesSelectionChange}
          >
            {effective.messages.map((message, messageIndex) => {
              const parsed = parseStored(message.content_json)
              const provenance = provenanceByMsgId[message.id]
              const isCompactionBoundary =
                contextUsage?.latest_compaction !== null &&
                contextUsage?.latest_compaction !== undefined &&
                message.position === contextUsage.latest_compaction.up_to_position

              const answerMeta =
                parsed.kind === "v4"
                  ? {
                      mode: parsed.answer.mode,
                      provider: parsed.answer.provider,
                      model: parsed.answer.model ?? null,
                      effort: parsed.answer.reasoning_effort ?? null,
                      retrievalMode: parsed.answer.retrieval_mode ?? null,
                      turnIntent: parsed.answer.turn_intent ?? null,
                    }
                  : parsed.kind === "v3"
                    ? {
                        mode: parsed.answer.mode,
                        provider: parsed.answer.provider,
                        model: parsed.answer.model ?? null,
                        effort: parsed.answer.reasoning_effort ?? null,
                        retrievalMode: parsed.answer.retrieval_mode ?? null,
                        turnIntent: null,
                      }
                    : parsed.kind === "v2"
                      ? {
                          mode: parsed.answer.mode,
                          provider: parsed.answer.provider,
                          model: parsed.answer.model ?? null,
                          effort: parsed.answer.reasoning_effort ?? null,
                          retrievalMode: parsed.answer.retrieval_mode ?? null,
                          turnIntent: null,
                        }
                      : null

              const showLegacyHeader = message.role === "assistant" && parsed.kind !== "v4"

              return (
                <li
                  key={message.id}
                  className={`sn-journal-message${selectMode && message.role === "assistant" && selectedTurnIds.has(message.id) ? " is-turn-selected" : ""}`}
                  data-role={message.role}
                  data-message-id={message.id}
                  aria-label={message.role === "user" ? "用户提问" : "助手回答"}
                  data-position={message.position}
                  data-schema-version={
                    parsed.kind === "v4"
                      ? "4"
                      : parsed.kind === "v3"
                        ? "3"
                        : parsed.kind === "v2"
                          ? "2"
                          : "1"
                  }
                >
                  {selectMode &&
                    message.role === "assistant" &&
                    message.status === "complete" && (
                      <label
                        className="sn-turn-select-bar"
                        data-testid={`turn-select-${message.id}`}
                      >
                        <input
                          type="checkbox"
                          checked={selectedTurnIds.has(message.id)}
                          onChange={() => {
                            setSelectedTurnIds((prev) => {
                              const next = new Set(prev)
                              if (next.has(message.id)) next.delete(message.id)
                              else next.add(message.id)
                              return next
                            })
                          }}
                        />
                        <span>
                          选择第{" "}
                          {turnIndexByMsgId.get(message.id) ?? 1} 轮问答
                        </span>
                      </label>
                    )}
                  {showLegacyHeader && (
                    <div className="sn-journal-message-head">
                      <div className="sn-journal-message-identity">
                        <span className="sn-journal-message-role">助手</span>
                        {answerMeta && (
                          <span className="sn-journal-msg-badges">
                            <span className="sn-journal-msg-badge">
                              {getTurnModeLabel(answerMeta.mode)}
                            </span>
                            <span className="sn-journal-msg-badge is-provider">
                              {getProviderLabel(answerMeta.provider)}
                            </span>
                            {answerMeta.model && (
                              <span
                                className="sn-journal-msg-badge sn-mono"
                                data-msg-model={answerMeta.model}
                              >
                                {answerMeta.model}
                              </span>
                            )}
                            {answerMeta.effort && (
                              <span
                                className="sn-journal-msg-badge"
                                data-msg-effort={answerMeta.effort}
                              >
                                推理：{formatReasoningEffortLabel(answerMeta.effort)}
                              </span>
                            )}
                            {(answerMeta.retrievalMode === "direct_read" ||
                              answerMeta.retrievalMode === "hybrid" ||
                              answerMeta.retrievalMode === "pageindex") && (
                              <span
                                className="sn-journal-msg-badge"
                                data-msg-retrieval={answerMeta.retrievalMode}
                                title={
                                  answerMeta.retrievalMode === "direct_read"
                                    ? "所选资料已完整直读并按章节建立引用定位"
                                    : answerMeta.retrievalMode === "pageindex"
                                      ? "已通过 PageIndex 目录树定位并整节精读"
                                      : "已结合关键词与语义向量进行混合检索"
                                }
                              >
                                {answerMeta.retrievalMode === "direct_read"
                                  ? "全文直读"
                                  : answerMeta.retrievalMode === "pageindex"
                                    ? "目录树精读"
                                    : "混合检索"}
                              </span>
                            )}
                            {answerMeta.turnIntent &&
                              answerMeta.turnIntent !== "auto" &&
                              answerMeta.turnIntent !== "general" && (
                                <span
                                  className="sn-journal-msg-badge"
                                  data-msg-intent={answerMeta.turnIntent}
                                >
                                  {TURN_INTENT_OPTIONS.find((item) => item.id === answerMeta.turnIntent)
                                    ?.shortLabel ?? answerMeta.turnIntent}
                                </span>
                              )}
                          </span>
                        )}
                      </div>
                      <span className="sn-journal-item-meta sn-mono">
                        {formatTimestamp(message.created_at)}
                      </span>
                    </div>
                  )}

                  <WebReferences key={message.active_version_index ?? 0}
                    items={parsed.kind !== "v1" && message.role === "assistant" && activeTurn?.targetMessageId !== message.id
                      ? parsed.answer.web_citations : undefined}
                    requested={parsed.kind !== "v1" && activeTurn?.targetMessageId !== message.id &&
                      "web_search" in message.content_json && message.content_json.web_search === true}>
                  {message.role === "assistant" && activeTurn?.targetMessageId === message.id ? (
                    <div
                      className="sn-journal-inplace-regen"
                      data-testid={`inplace-regen-${message.id}`}
                    >
                      <div className="sn-journal-inplace-regen-head">
                        <span>
                          正在重新生成
                          {activeTurn.regenerateStyle && activeTurn.regenerateStyle !== "retry"
                            ? ` · ${formatVersionStyleTag(activeTurn.regenerateStyle)}`
                            : ""}
                        </span>
                      </div>
                      {activeTurn.thinkingText.length > 0 && (
                        <ChatReasoningBlock
                          thinkingText={activeTurn.thinkingText}
                          isStreaming={activeTurn.status === "running"}
                          hasAnswerStarted={activeTurn.streamingText.length > 0}
                        />
                      )}
                      {activeTurn.streamingText.length > 0 && (
                        <div
                          className="sn-journal-streaming-preview"
                          data-testid="turn-streaming-preview"
                          aria-live="polite"
                        >
                          <div className="sn-journal-streaming-body">
                            <V4MessageView
                              rawText={activeTurn.streamingText}
                              streaming={activeTurn.status === "running"}
                              messageId={activeTurn.runId}
                              notebookId={notebookId}
                              citationDisplay="hidden"
                            />
                            {activeTurn.status === "running" && (
                              <span
                                className="sn-journal-stream-caret"
                                aria-hidden="true"
                              />
                            )}
                          </div>
                        </div>
                      )}
                      <div
                        className={`sn-journal-turn-status-bar is-${activeTurn.status}${activeTurn.streamingText.length > 0 && activeTurn.status === "running" ? " is-quiet-streaming" : ""}`}
                        role={activeTurn.status === "error" ? "alert" : "status"}
                        data-testid="turn-live-status"
                      >
                        <span className="sn-journal-turn-status-text">
                          {activeTurn.status === "running" && (
                            <DotFieldLoader size={14} label="AI 正在生成" />
                          )}
                          <span>
                            {activeTurn.status === "error"
                              ? activeTurn.errorMessage ?? activeTurn.stageText
                              : activeTurn.stageText}
                          </span>
                        </span>
                        {activeTurn.status !== "running" && (
                          <div className="sn-journal-turn-status-actions">
                            {activeTurn.status === "still_running" && (
                              <button
                                type="button"
                                className="sn-journal-btn"
                                onClick={() => setAttempt((n) => n + 1)}
                              >
                                刷新历史
                              </button>
                            )}
                            {(activeTurn.status === "error" ||
                              activeTurn.status === "cancelled") && (
                              <>
                                {activeTurn.retryable && (
                                  <button
                                    type="button"
                                    className="sn-journal-btn sn-journal-btn-primary"
                                    onClick={handleRetryTurn}
                                  >
                                    重试
                                  </button>
                                )}
                                <button
                                  type="button"
                                  className="sn-journal-btn"
                                  onClick={() => setActiveTurn(null)}
                                >
                                  保留原回答
                                </button>
                              </>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  ) : message.role === "user" ? (
                    <div
                      className="sn-journal-message-text"
                      title={
                        provenance && provenance.sourceNames.length > 0
                          ? `${getTurnModeLabel(provenance.mode)} · ${provenance.sourceNames.join("、")} · ${formatTimestamp(message.created_at)}`
                          : formatTimestamp(message.created_at)
                      }
                    >
                      {message.attachments && message.attachments.length > 0 && (
                        <div
                          className="sn-user-msg-attachments"
                          data-testid={`user-msg-attachments-${message.id}`}
                        >
                          {message.attachments.map(currentAttachment).map((att) =>
                            att.kind === "image" && att.preview_url ? (
                              <div key={att.id} className="sn-user-msg-att-img-card">
                                <button
                                  type="button"
                                  className="sn-user-msg-att-img-btn"
                                  title={`点击放大查看：${att.filename}`}
                                  onClick={() =>
                                    setZoomedImage({
                                      url: att.preview_url!,
                                      filename: att.filename,
                                    })
                                  }
                                >
                                  <WorkspaceImage
                                    src={att.preview_url}
                                    alt={att.filename}
                                    loading="lazy"
                                    className="sn-user-msg-att-img"
                                  />
                                </button>
                                <button
                                  type="button"
                                  className={`sn-user-msg-att-archive-btn${att.saved_source_id ? " is-saved" : ""}`}
                                  disabled={Boolean(att.saved_source_id) || savingAttIds.has(att.id)}
                                  title={att.saved_source_id ? "已存入本课资料库" : "存入本课资料库以便长期检索"}
                                  data-testid={`archive-att-${att.id}`}
                                  onClick={() => void handleSaveAttachmentToSources(att.id)}
                                >
                                  {att.saved_source_id ? <Check size={11} /> : <Archive size={11} />}
                                  <span>{att.saved_source_id ? "已存资料" : "存资料"}</span>
                                </button>
                              </div>
                            ) : (
                              <div key={att.id} className="sn-user-msg-att-doc">
                                <FileText size={13} />
                                <span className="sn-user-msg-att-doc-name" title={att.filename}>
                                  {att.filename}
                                </span>
                                <button
                                  type="button"
                                  className={`sn-user-msg-att-archive-btn${att.saved_source_id ? " is-saved" : ""}`}
                                  disabled={Boolean(att.saved_source_id) || savingAttIds.has(att.id)}
                                  data-testid={`archive-att-${att.id}`}
                                  onClick={() => void handleSaveAttachmentToSources(att.id)}
                                >
                                  {att.saved_source_id ? "已存资料" : "存入资料"}
                                </button>
                              </div>
                            ),
                          )}
                        </div>
                      )}
                      {parsed.kind === "v1" ? parsed.text : ""}
                      {"exam_context" in message.content_json && message.content_json.exam_context && <details>
                        <summary>随提问附带的试题</summary>
                        <SafeMarkdownContent content={message.content_json.exam_context} />
                        {"exam_image_count" in message.content_json &&
                          Array.from({ length: message.content_json.exam_image_count ?? 0 }, (_, index) =>
                            <WorkspaceImage className="sn-study-history-image" loading="lazy" key={index}
                              src={`/api/v1/notebooks/${encodeURIComponent(notebookId)}/conversations/${encodeURIComponent(message.conversation_id)}/messages/${encodeURIComponent(message.id)}/question-images/${index + 1}`}
                              alt={`原题截图 ${index + 1}`} />)}
                      </details>}
                    </div>
                  ) : parsed.kind === "v1" ? (
                    <>
                      <HistoryMarkdown text={parsed.text}
                        defer={effective.messages.length>=24 && messageIndex<effective.messages.length-6} />
                      <div className="sn-rich-msg-actions" role="group" aria-label="回复操作">
                        <CopyMorphButton
                          className="sn-rich-action-btn"
                          label="复制 Markdown"
                          copiedLabel="已复制 Markdown"
                          copied={copiedMsgId === message.id}
                          onCopy={async () => {
                            await navigator.clipboard.writeText(parsed.text)
                            setCopiedMsgId(message.id)
                            window.setTimeout(() => setCopiedMsgId(null), 1800)
                          }}
                        />
                        <button
                          type="button"
                          className="sn-rich-action-btn"
                          onClick={() =>
                            setSaveNoteDraft({
                              markdown: parsed.text,
                              title: conversationTitle || "课程问答摘录",
                            })
                          }
                        >
                          保存到笔记
                        </button>
                        <button
                          type="button"
                          className="sn-rich-action-btn"
                          onClick={() => {
                            void createFlashcard(notebookId, {
                              card_type: "qa",
                              front: conversationTitle || "课程对话核心知识点",
                              back: parsed.text.slice(0, 1800),
                              source_citation: `会话「${conversationTitle || "当前对话"}」`,
                            }).then(() => {
                              setCopiedMsgId(`fc:${message.id}`)
                              window.setTimeout(() => setCopiedMsgId(null), 1800)
                            }).catch(() => {})
                          }}
                        >
                          {copiedMsgId === `fc:${message.id}` ? "已存为闪卡" : "存为闪卡"}
                        </button>
                        {onBranchFromMessage && (
                          <button
                            type="button"
                            className="sn-rich-action-btn"
                            data-testid={`branch-msg-${message.id}`}
                            disabled={branchingMsgId === message.id}
                            onClick={() => void handleBranchReply(message.id)}
                          >
                            {branchingMsgId === message.id ? "分支创建中…" : "创建分支"}
                          </button>
                        )}
                      </div>
                    </>
                  ) : parsed.kind === "v4" ? (
                    (() => {
                      let pairedUserQuestion = ""
                      let pairedUserMessageId: string | null = null
                      let pairedUserAttachments: readonly ChatAttachmentMeta[] = []
                      for (let idx = messageIndex - 1; idx >= 0; idx -= 1) {
                        const prev = effective.messages[idx]
                        if (prev?.role === "user") {
                          pairedUserMessageId = prev.id
                          pairedUserQuestion =
                            "text" in prev.content_json
                              ? String(prev.content_json.text ?? "")
                              : ""
                          pairedUserAttachments = prev.attachments?.map(currentAttachment) ?? []
                          break
                        }
                      }
                      return (
                        <V4HistoryMessageCard
                          messageId={message.id}
                          notebookId={notebookId}
                          conversationId={conversationId}
                          conversationTitle={conversationTitle || ""}
                          createdAt={message.created_at}
                          answer={parsed.answer}
                          parts={parsed.parts}
                          initialUiState={message.ui_state_json ?? null}
                          versions={message.versions}
                          activeVersionIndex={message.active_version_index ?? 0}
                          switchingVersion={switchingVersionMsgId === message.id}
                          pairedUserQuestion={pairedUserQuestion}
                          pairedUserMessageId={pairedUserMessageId}
                          pairedUserAttachments={pairedUserAttachments}
                          isRunningTurn={isRunningTurn}
                          isTurnCancelling={Boolean(activeTurn?.cancelling)}
                          showInlineCitations={inlineCitationMsgIds.has(message.id)}
                          copiedMsgId={
                            copiedMsgId === message.id || copiedMsgId === `fc:${message.id}`
                              ? copiedMsgId
                              : null
                          }
                          branchingMsgId={branchingMsgId === message.id ? branchingMsgId : null}
                          unavailableCitationKeys={unavailableCitationKeys}
                          hasBranchHandler={Boolean(onBranchFromMessage)}
                          onToggleInlineCitations={handleToggleInlineCitations}
                          onUiStateChange={handleV4UiStateChange}
                          onOpenCitation={onOpenCitation}
                          onAskFollowUp={handleV4AskFollowUp}
                          onRetryTruncated={handleV4RetryTruncated}
                          onRegenerate={handleRegenerateMessage}
                          onSwitchVersion={handleSwitchMessageVersion}
                          onSubmitClarify={handleV4SubmitClarify}
                          onPinRetry={handleV4PinRetry}
                          onCopyRaw={handleCopyRawMessage}
                          onSaveToNote={handleOpenSaveToNote}
                          onSaveFlashcard={handleSaveRawFlashcard}
                          onSaveMistake={handleOpenMistakeImport}
                          onBranchReply={handleV4BranchReply}
                        />
                      )
                    })()
                  ) : parsed.kind === "v3" ? (
                    <RichReplyV3View
                      notebookId={notebookId}
                      messageId={message.id}
                      answer={parsed.answer}
                      onOpenCitation={onOpenCitation}
                      unavailableCitationKeys={unavailableCitationKeys}
                      onSaveToNote={(markdown, suggestedTitle) =>
                        setSaveNoteDraft({
                          markdown,
                          webMessageId: parsed.answer.web_citations?.length ? message.id : undefined,
                          title: suggestedTitle || conversationTitle || "课程问答摘录",
                        })
                      }
                      onFollowUp={handleInsertFollowUp}
                      onBranchFromMessage={
                        onBranchFromMessage ? (msgId) => void handleBranchReply(msgId) : undefined
                      }
                    />
                  ) : (
                    <div className="sn-journal-answer-v2">
                      {(() => {
                        const citationsById = new Map<string, CitationSnapshot>(
                          parsed.answer.citations.map((c) => [
                            c.citation_id,
                            c,
                          ]),
                        )
                        const partitioned = partitionOfflineAnswerParts(
                          parsed.answer.parts,
                          parsed.answer.provider,
                        )
                        const moreOpen = expandedMoreEvidence.has(message.id)
                        const morePanelId = `sn-more-evidence-${message.id}`
                        const previous = effective.messages[messageIndex - 1]
                        const question =
                          parsed.answer.provider === "offline" &&
                          previous?.role === "user" &&
                          previous.position + 1 === message.position
                            ? parseHistoryMessageContent(previous.content_json)
                            : null
                        const matchTerms = question?.kind === "v1"
                          ? evidenceTerms(question.text)
                          : undefined

                        const renderPart = ({ part, index: pIdx }: IndexedAnswerPart) => {
                          const partCitations = part.citation_ids
                            .map((id) => citationsById.get(id))
                            .filter(
                              (item): item is CitationSnapshot =>
                                item !== undefined,
                            )
                          const offlineLiteralExcerpt =
                            parsed.answer.provider === "offline" &&
                            part.origin === "course"
                              ? extractOfflineLiteralExcerpt(part.markdown)
                              : null
                          const renderOfflineAsMarkdown =
                            offlineLiteralExcerpt !== null &&
                            shouldRenderOfflineExcerptAsMarkdown(partCitations)
                          const partRawKey = `part:${message.id}:${pIdx}`
                          const showPartRaw =
                            renderOfflineAsMarkdown && rawExcerptKeys.has(partRawKey)
                          return (
                            <div
                              key={`${message.id}-part-${pIdx}`}
                              className="sn-journal-answer-part"
                              data-origin={part.origin}
                            >
                              <div className="sn-journal-part-origin">
                                <span>
                                  {originToLabel(part.origin, {
                                    isOfflineLiteralEvidence:
                                      offlineLiteralExcerpt !== null,
                                  })}
                                </span>
                                {renderOfflineAsMarkdown && (
                                  <button
                                    type="button"
                                    className="sn-journal-raw-toggle-btn"
                                    aria-pressed={showPartRaw}
                                    onClick={() => toggleRawExcerpt(partRawKey)}
                                  >
                                    {showPartRaw ? "排版显示" : "查看原文"}
                                  </button>
                                )}
                              </div>
                              {offlineLiteralExcerpt !== null ? (
                                renderOfflineAsMarkdown && !showPartRaw ? (
                                  <div
                                    className="sn-journal-offline-excerpt sn-journal-offline-excerpt-md"
                                    data-excerpt-display="markdown"
                                  >
                                    <SafeMarkdownContent
                                      content={offlineLiteralExcerpt}
                                      className="sn-journal-message-markdown"
                                      matchTerms={matchTerms}
                                    />
                                  </div>
                                ) : renderOfflineAsMarkdown && showPartRaw ? (
                                  <div
                                    className="sn-journal-offline-excerpt"
                                    data-excerpt-display="raw"
                                  >
                                    {highlightEvidenceText(offlineLiteralExcerpt, matchTerms)}
                                  </div>
                                ) : (
                                  <SafePlainMathContent
                                    content={offlineLiteralExcerpt}
                                    className="sn-journal-offline-excerpt"
                                    data-excerpt-display="plain"
                                    matchTerms={matchTerms}
                                  />
                                )
                              ) : (
                                <SafeMarkdownContent content={part.markdown} />
                              )}

                              <CitationMarkers messageId={message.id} ids={part.citation_ids} citations={citationsById} />
                            </div>
                          )
                        }

                        return (
                          <>
                            {partitioned.primary.map(renderPart)}
                            {partitioned.collapsedCourse.length > 0 && (
                              <div className="sn-journal-more-evidence-wrap">
                                <button
                                  type="button"
                                  className="sn-journal-more-evidence-btn"
                                  aria-expanded={moreOpen}
                                  aria-controls={morePanelId}
                                  onClick={() => toggleMoreEvidence(message.id)}
                                >
                                  {moreOpen
                                    ? `收起更多出处（${partitioned.collapsedCourse.length} 条）`
                                    : `更多出处（其余 ${partitioned.collapsedCourse.length} 条）`}
                                </button>
                                {moreOpen && (
                                  <div
                                    id={morePanelId}
                                    className="sn-journal-more-evidence-list"
                                    role="region"
                                    aria-label="更多出处"
                                  >
                                    {partitioned.collapsedCourse.map(renderPart)}
                                  </div>
                                )}
                              </div>
                            )}
                            {partitioned.trailing.map(renderPart)}
                            {parsed.answer.learning_blocks &&
                              parsed.answer.learning_blocks.length > 0 && (
                                <LearningBlocksView
                                  messageId={message.id}
                                  blocks={parsed.answer.learning_blocks}
                                  citationsById={citationsById}
                                />
                              )}
                            <AnswerCitations messageId={message.id} citations={citationsById}
                              onOpenCitation={onOpenCitation} unavailable={unavailableCitationKeys} matchTerms={matchTerms} />
                            <div className="sn-rich-msg-actions" role="group" aria-label="回复操作">
                              <AnswerVersionSwitcher
                                messageId={message.id}
                                versions={message.versions}
                                activeVersionIndex={message.active_version_index ?? 0}
                                disabled={isRunningTurn}
                                switching={switchingVersionMsgId === message.id}
                                onSelectVersion={handleSwitchMessageVersion}
                              />
                              <CopyMorphButton
                                className="sn-rich-action-btn"
                                label="复制 Markdown"
                                copiedLabel="已复制 Markdown"
                                copied={copiedMsgId === message.id}
                                onCopy={async () => {
                                  await navigator.clipboard.writeText(serializeV2ToMarkdown(parsed.answer))
                                  setCopiedMsgId(message.id)
                                  window.setTimeout(() => setCopiedMsgId(null), 1800)
                                }}
                              />
                              <AnswerRegenerateMenu
                                messageId={message.id}
                                disabled={isRunningTurn}
                                triggerClassName="sn-rich-action-btn"
                                showLabel
                                onSelectStyle={handleRegenerateMessage}
                              />
                              <button
                                type="button"
                                className="sn-rich-action-btn"
                                onClick={() =>
                                  setSaveNoteDraft({
                                    markdown: serializeV2ToMarkdown(parsed.answer),
                                    webMessageId: parsed.answer.web_citations?.length ? message.id : undefined,
                                    title: conversationTitle || "课程问答摘录",
                                  })
                                }
                              >
                                保存到笔记
                              </button>
                              <button
                                type="button"
                                className="sn-rich-action-btn"
                                onClick={() => {
                                  const md = serializeV2ToMarkdown(parsed.answer)
                                  void createFlashcard(notebookId, {
                                    card_type: "qa",
                                    front: conversationTitle || "课程对话核心知识点",
                                    back: md.slice(0, 1800),
                                    source_citation: `会话「${conversationTitle || "当前对话"}」`,
                                  }).then(() => {
                                    setCopiedMsgId(`fc:${message.id}`)
                                    window.setTimeout(() => setCopiedMsgId(null), 1800)
                                  }).catch(() => {})
                                }}
                              >
                                {copiedMsgId === `fc:${message.id}` ? "已存为闪卡" : "存为闪卡"}
                              </button>
                              {onBranchFromMessage && (
                                <button
                                  type="button"
                                  className="sn-rich-action-btn"
                                  data-testid={`branch-msg-${message.id}`}
                                  disabled={branchingMsgId === message.id}
                                  onClick={() => void handleBranchReply(message.id)}
                                >
                                  {branchingMsgId === message.id ? "分支创建中…" : "创建分支"}
                                </button>
                              )}
                            </div>
                          </>
                        )
                      })()}
                    </div>
                  )}
                  </WebReferences>
                  {isCompactionBoundary && (
                    <div
                      className="sn-compaction-divider"
                      role="note"
                      data-testid="compaction-divider"
                    >
                      <span>
                        以上 {contextUsage.latest_compaction?.compacted_turn_count} 轮已通过 /compact 压缩为上下文摘要
                      </span>
                    </div>
                  )}
                </li>
              )
            })}

            {activeTurn && !activeTurn.targetMessageId && (
              <li
                className="sn-journal-message sn-journal-pending-turn"
                data-role="user"
                aria-label="当前提问"
                data-turn-status={activeTurn.status}
              >
                <div className="sn-journal-message-text">
                  {activeTurn.input.question}
                </div>

                {activeTurn.thinkingText.length > 0 && (
                  <ChatReasoningBlock
                    thinkingText={activeTurn.thinkingText}
                    isStreaming={activeTurn.status === "running"}
                    hasAnswerStarted={activeTurn.streamingText.length > 0}
                  />
                )}

                {activeTurn.streamingText.length > 0 && (
                  <div
                    className="sn-journal-streaming-preview"
                    data-testid="turn-streaming-preview"
                    aria-live="polite"
                  >
                    <div className="sn-journal-streaming-body">
                      <V4MessageView
                        rawText={activeTurn.streamingText}
                        streaming={activeTurn.status === "running"}
                        messageId={activeTurn.runId}
                        notebookId={notebookId}
                        citationDisplay="hidden"
                      />
                      {activeTurn.status === "running" && (
                        <span
                          className="sn-journal-stream-caret"
                          aria-hidden="true"
                        />
                      )}
                    </div>
                  </div>
                )}

                <div
                  className={`sn-journal-turn-status-bar is-${activeTurn.status}${activeTurn.streamingText.length > 0 && activeTurn.status === "running" ? " is-quiet-streaming" : ""}`}
                  role={activeTurn.status === "error" ? "alert" : "status"}
                  data-testid="turn-live-status"
                >
                  <span className="sn-journal-turn-status-text">
                    {activeTurn.status === "running" && (
                      <DotFieldLoader size={14} label="AI 正在生成" />
                    )}
                    <span>
                      {activeTurn.status === "error"
                        ? activeTurn.errorMessage ?? activeTurn.stageText
                        : activeTurn.stageText}
                    </span>
                  </span>
                  {activeTurn.status !== "running" && (
                    <div className="sn-journal-turn-status-actions">
                      {activeTurn.status === "still_running" && (
                        <button
                          type="button"
                          className="sn-journal-btn"
                          onClick={() => setAttempt((n) => n + 1)}
                        >
                          刷新历史
                        </button>
                      )}
                      {(activeTurn.status === "error" ||
                        activeTurn.status === "cancelled") && (
                        <>
                          {activeTurn.retryable && activeTurn.retrySnapshot.webNotice &&
                            <small>{activeTurn.retrySnapshot.webNotice} 重试沿用原联网方式。</small>}
                          {activeTurn.retryable && (
                            <button
                              type="button"
                              className="sn-journal-btn sn-journal-btn-primary"
                              onClick={handleRetryTurn}
                            >
                              {activeTurn.input.web_search ? (activeTurn.input.visual_review ? "联网重试并发送课件原图" : "联网重试") : activeTurn.input.visual_review ? "重试并重新发送课件原图" : "重试"}
                            </button>
                          )}
                          <button
                            type="button"
                            className="sn-journal-btn"
                            onClick={() => setActiveTurn(null)}
                          >
                            关闭提示
                          </button>
                        </>
                      )}
                    </div>
                  )}
                </div>
              </li>
            )}
          </ol>
        )}
      </div>
      <ScrollToBottomPill
        visible={scrolledUp}
        hasNewActivity={Boolean(activeTurn && activeTurn.status === "running")}
        onClick={() => {
          const box = messagesScrollRef.current
          if (!box) return
          autoScrollUntilRef.current = performance.now() + 1200
          prevScrollTopRef.current = box.scrollTop
          followingMessagesRef.current = true
          setScrolledUp(false)
          requestAnimationFrame(() => {
            if (messagesScrollRef.current !== box || !followingMessagesRef.current) return
            box.scrollTo({
              top: box.scrollHeight,
              behavior: prefersReducedMotion() ? "auto" : "smooth",
            })
          })
        }}
      />
      </div>

      {selectMode && completedTurns.length > 0 && (
        <div
          className="sn-multi-select-bar"
          role="region"
          aria-label="多选问答批量操作"
          data-testid="conv-multi-select-bar"
        >
          <span className="sn-multi-select-count">
            已选 <strong>{selectedTurnIds.size}</strong> / {completedTurns.length} 轮
          </span>
          <div className="sn-multi-select-actions">
            <button
              type="button"
              className="sn-journal-btn"
              onClick={() =>
                setSelectedTurnIds(new Set(completedTurns.map((t) => t.assistantMessageId)))
              }
            >
              全选
            </button>
            <button
              type="button"
              className="sn-journal-btn"
              disabled={selectedTurnIds.size === 0}
              onClick={() => setSelectedTurnIds(new Set())}
            >
              清空
            </button>
            <button
              type="button"
              className="sn-journal-btn sn-journal-btn-primary"
              data-testid="conv-multi-save-note-btn"
              disabled={selectedTurnIds.size === 0}
              onClick={() => {
                void handleOpenMultiSaveNote()
              }}
            >
              存入笔记（{selectedTurnIds.size}）
            </button>
            <button
              type="button"
              className="sn-journal-btn"
              data-testid="conv-multi-export-btn"
              disabled={selectedTurnIds.size === 0}
              onClick={() => {
                setExportInitialIds(Array.from(selectedTurnIds))
                setExportDialogOpen(true)
              }}
            >
              导出 Markdown
            </button>
          </div>
        </div>
      )}

      <form
        ref={composerRef}
        className="sn-journal-composer"
        onSubmit={event => {
          event.preventDefault()
          const submitter = (event.nativeEvent as SubmitEvent).submitter
          if (!openMenu && !photos && !attachMenu && submitter?.matches(".sn-composer-send-btn"))
            handleSubmitQuestion(event)
        }}
        aria-label="提问编辑区"
      >
        <div className="sn-composer-shell">
          {selectedQuote && (
            <div
              className="sn-selection-followup-bar"
              role="region"
              aria-label="选段追问"
              data-testid="conversation-selection-followup-bar"
              onMouseDown={(e) => e.preventDefault()}
              onPointerDown={(e) => e.preventDefault()}
            >
              <span className="sn-selection-followup-text" title={selectedQuote.preview}>
                已选片段：「{selectedQuote.preview}」
              </span>
              <div className="sn-rich-head-tools sn-selection-followup-actions">
                <button
                  type="button"
                  className={`sn-journal-btn sn-selection-followup-copy${quoteCopyState === "copied" ? " is-copied" : ""}`}
                  data-testid="conversation-selection-copy-btn"
                  onClick={() => void handleCopySelectedQuote()}
                >
                  {quoteCopyState === "copied" ? <Check size={13} /> : <Copy size={13} />}
                  <span>
                    {quoteCopyState === "copied"
                      ? "已复制"
                      : quoteCopyState === "failed"
                        ? "请手动复制"
                        : "复制"}
                  </span>
                </button>
                <button
                  type="button"
                  className="sn-journal-btn sn-journal-btn-primary"
                  data-testid="conversation-selection-ask-btn"
                  onClick={() =>
                    handleInsertFollowUp(`> ${selectedQuote.fullText}\n\n请进一步解释这段内容：`)
                  }
                >
                  追问选中内容
                </button>
                <button
                  type="button"
                  className="sn-journal-chip-remove"
                  aria-label="取消选段追问"
                  data-testid="conversation-selection-close-btn"
                  onClick={() => setSelectedQuote(null)}
                >
                  ×
                </button>
              </div>
            </div>
          )}

          {standaloneImages.length > 0 && (
            <div className="sn-journal-visual-consent" role="status" data-testid="standalone-image-notice">
              <span>
                检索命中「{standaloneImages[0].filename}」{standaloneImages.length > 1 ? `等 ${standaloneImages.length} 份图片` : ""}时，
                {provider === "responses" && !subscriptionModel ? "订阅配置的视觉模型" : "当前模型"}
                可能收到图片（最多 2 张）。可在资料中取消选择。{imageBackupNotice}
              </span>
            </div>
          )}

          {visualReviewConsentText && (
            <div
              className="sn-journal-visual-consent"
              role="status"
              data-testid="visual-review-consent"
            >
              <span>{visualReviewConsentText}{imageBackupNotice}</span>
            </div>
          )}

          {selectionNotice && (
            <div className="sn-journal-inline-warn" role="status">
              <span>{selectionNotice}</span>
              <button
                type="button"
                className="sn-journal-chip-remove"
                aria-label="关闭来源变更提示"
                onClick={() => setSelectionNotice(null)}
              >
                ×
              </button>
            </div>
          )}

          {compactNotice && (
            <div className="sn-journal-inline-warn" role="status" data-testid="compact-status-notice">
              <span>{compactNotice}</span>
              <button
                type="button"
                className="sn-journal-chip-remove"
                aria-label="关闭压缩提示"
                onClick={() => setCompactNotice(null)}
              >
                ×
              </button>
            </div>
          )}

          {questionInput.trimStart().startsWith("/") && (
            <div className="sn-slash-menu" role="listbox" aria-label="快捷斜杠指令">
              <button
                type="button"
                className="sn-slash-item"
                disabled={compacting || isRunningTurn || !contextUsage?.can_compact}
                onClick={() => {
                  const trimmed = questionInput.trim()
                  const extra = trimmed.startsWith("/compact")
                    ? trimmed.slice("/compact".length).trim() || undefined
                    : undefined
                  void handleCompactContext(1, extra, questionInput)
                }}
              >
                <span className="sn-code-font">/compact</span>
                <span className="sn-slash-desc">
                  {contextUsage?.can_compact
                    ? "压缩历史上下文为摘要，释放窗口空间（本地执行）"
                    : "当前暂无可压缩的历史轮次"}
                </span>
              </button>
              <button type="button" className="sn-slash-item" onClick={() => {
                setQuestionInput(current => current.trim() === "/" ? "" : current)
                setOpenMenu("tools")
              }}>打开学习工具箱</button>
            </div>
          )}

          {recovery === "error" && (
            <div className="sn-journal-alert" role="alert">
              <span>未能核对上次的临时附件，已暂停发送。</span>
              <button type="button" className="sn-journal-link-action" onClick={attachmentDraft.retry}>重新读取</button>
            </div>
          )}
          {(recovery === "confirm" || recovery === "missing") && !failedRemoval && (
            <div className="sn-journal-alert" role="status">
              <span>{recovery === "missing" ? "部分临时附件已不可用。" : "已找回上次未发送的附件。"}请核对附件和模型。</span>
              <button type="button" className="sn-journal-link-action" disabled={attachmentsBusy}
                onClick={attachmentDraft.confirm}>{pendingAttachments.length ? "确认使用附件" : "知道了"}</button>
            </div>
          )}
          {failedRemoval && !removingId && (
            <div className="sn-journal-alert" role="alert">
              <span>附件移除失败，请重试。移除成功前已暂停发送。</span>
              <button type="button" className="sn-journal-link-action"
                onClick={() => void handleRemovePendingAttachment(failedRemoval)}>重试移除</button>
            </div>
          )}
          {composerError && (
            <div className="sn-journal-alert" role="alert">
              {composerError === SOURCE_REQUIRED ? <>
                <span>仅限资料 · {sourceHint}</span>
                {!loadingSources && readySources.length > 0 && <button type="button" className="sn-journal-link-action"
                  disabled={isRunningTurn} onClick={selectAllReadySources}>选入已就绪资料</button>}
              </> : <span>{composerError}</span>}
            </div>
          )}

          <div
            className={`sn-composer-card${isDragOverComposer ? " is-drag-over" : ""}`}
            onDragOver={handleComposerDragOver}
            onDragLeave={event => {
              if (!(event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget))) setIsDragOverComposer(false)
            }}
            onDrop={handleComposerDrop}
          >
            <input
              ref={quickUploadInputRef}
              type="file"
              multiple
              accept={ACCEPTED_SOURCE_EXTENSIONS}
              style={{ display: "none" }}
              data-testid="composer-quick-upload-input"
              onChange={(e) => {
                const picked = Array.from(e.target.files ?? [])
                e.target.value = ""
                if (picked.length > 0) {
                  void handleQuickUploadFiles(picked)
                }
              }}
            />
            <input
              ref={chatAttachInputRef}
              type="file"
              multiple
              accept="image/*,.pdf,.docx,.pptx,.md,.markdown,.txt,.csv,.tsv,.json,.py,.sql,.js,.ts,.java,.c,.cpp"
              style={{ display: "none" }}
              data-testid="composer-temp-attach-input"
              onChange={(e) => {
                const picked = Array.from(e.target.files ?? [])
                e.target.value = ""
                if (picked.length > 0) {
                  if(navigation?.mobile && picked.every(file=>file.type.startsWith("image/")))setPhotos(picked)
                  else void handleUploadTempAttachments(picked)
                }
              }}
            />
            {isDragOverComposer && (
              <div className="sn-composer-drop-hint" role="status">
                松开添加本轮附件 · 最多 9 张图片、3 份文档
              </div>
            )}
            {(quickUploadStatus || attachmentsBusy) && (
              <div className="sn-composer-upload-status" role="status" data-testid="composer-upload-status">
                {uploadingAttachments ? "正在准备临时附件…" : removingId ? "正在移除附件…" : quickUploadStatus}
              </div>
            )}
            {openMenu === "sources" && (
              <ChatSheet dismiss={() => setOpenMenu(null)}
                id={pickerId}
                className="sn-composer-popover sn-composer-popover-left sn-composer-sources-popover"
                role="region"
                aria-label="课程资料与回答依据"
              >
                <div className="sn-composer-popover-head">
                  <span className="sn-composer-popover-title">
                    {mode === "free"
                      ? "资料与回答依据"
                      : `课程资料（${selectedSources.length}/${MAX_SELECTED_SOURCES}）`}
                  </span>
                  <button
                    type="button"
                    className="sn-journal-chip-remove"
                    aria-label="关闭资料选择菜单"
                    onClick={() => setOpenMenu(null)}
                  >
                    ×
                  </button>
                </div>

                <div className="sn-composer-popover-block">
                  <span className="sn-composer-popover-label">回答依据</span>
                  <div
                    className="sn-journal-mode-group sn-composer-seg-full"
                    role="radiogroup"
                    aria-label="回答模式"
                  >
                    {MODE_OPTIONS.map((option) => {
                      const checked = mode === option.id
                      return (
                        <button
                          key={option.id}
                          type="button"
                          role="radio"
                          aria-checked={checked}
                          disabled={isRunningTurn}
                          className={`sn-journal-mode-btn${checked ? " is-active" : ""}`}
                          onClick={() => {
                            userTouchedModeRef.current = true
                            setMode(option.id)
                            setComposerError(null)
                          }}
                        >
                          {option.label}
                        </button>
                      )
                    })}
                  </div>
                  {mode !== "free" && selectedSources.length > 0 && (
                    <span className="sn-composer-popover-hint">
                      提问时会向模型发送所选文件名和相关内容，短资料可能全文发送。
                    </span>
                  )}
                </div>

                {mode === "free" ? (
                  <p className="sn-journal-picker-empty" style={{ marginTop: 8 }}>
                    当前为自由问答模式，不检索课程资料库；如需结合课件请在上方切至「仅限资料」或「智能混合」。
                  </p>
                ) : (
                  <>
                    <div className="sn-composer-popover-subbar">
                      <span className="sn-composer-popover-hint">
                        {loadingSources
                          ? "正在同步资料…"
                          : readySources.length === 0
                            ? "暂无可检索资料"
                            : needsSourceForCurrentMode
                              ? sourceHint
                              : `可选 ${readySources.length} 份已索引资料`}
                      </span>
                      <div className="sn-composer-popover-subactions">
                        <button
                          type="button"
                          className="sn-journal-link-action"
                          disabled={isRunningTurn}
                          data-testid="composer-upload-supplementary-btn"
                          onClick={() => quickUploadInputRef.current?.click()}
                        >
                          + 上传至本课资料
                        </button>
                        {readySources.length > 0 &&
                          selectedSources.length < Math.min(readySources.length, MAX_SELECTED_SOURCES) && (
                            <button
                              type="button"
                              className="sn-journal-link-action"
                              disabled={isRunningTurn}
                              onClick={selectAllReadySources}
                            >
                              全选
                            </button>
                          )}
                        {selectedSources.length > 0 && (
                          <button
                            type="button"
                            className="sn-journal-link-action"
                            disabled={isRunningTurn}
                            onClick={clearAllSelectedSources}
                          >
                            清空
                          </button>
                        )}
                      </div>
                    </div>

                {readySources.length === 0 ? (
                  <p className="sn-journal-picker-empty">
                    {sourceHint}
                  </p>
                ) : (
                  <>
                    {readySources.length > 3 && (
                      <div className="sn-source-tag-picker-wrap">
                        <TagPicker
                          className="sn-source-tag-picker"
                          ariaLabel="快速检索并选择资料"
                          placeholder="输入文件名快速勾选资料…"
                          maxItems={MAX_SELECTED_SOURCES}
                          disabled={isRunningTurn}
                          showAllOnFocus={false}
                          selected={selectedSources.map((s) => s.id)}
                          options={readySources.map((s) => ({
                            value: s.id,
                            label: s.filename,
                            meta: `v${s.version}`,
                          }))}
                          onChange={(ids) => {
                            userTouchedSourcesRef.current = true
                            setSelectionNotice(null)
                            setComposerError(null)
                            const byId = new Map(readySources.map((s) => [s.id, s]))
                            setSelectedSources(
                              ids
                                .map((id) => byId.get(id))
                                .filter((s): s is SourceItem => Boolean(s))
                                .map((s) => ({ id: s.id, filename: s.filename, version: s.version })),
                            )
                          }}
                        />
                      </div>
                    )}
                    {courseFolders.length === 0 ? (
                  <ul className="sn-journal-picker-list">
                    {readySources.map((src) => {
                      const checked = selectedSources.some(
                        (entry) => entry.id === src.id,
                      )
                      const disabled =
                        isRunningTurn ||
                        (!checked && selectedSources.length >= MAX_SELECTED_SOURCES)
                      return (
                        <li key={src.id} className="sn-journal-picker-item">
                          <label className="sn-journal-picker-label">
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={disabled}
                              onChange={() => toggleSourceSelection(src)}
                            />
                            <span className="sn-journal-picker-filename">
                              {src.filename}
                            </span>
                            <span className="sn-journal-picker-version sn-mono">
                              v{src.version}
                            </span>
                          </label>
                        </li>
                      )
                    })}
                  </ul>
                ) : (
                  <div className="sn-journal-picker-groups">
                    {groupSourceItems(readySources, courseFolders).map((sec) => {
                      const allChecked = sec.items.every((item) =>
                        selectedSources.some((entry) => entry.id === item.id),
                      )
                      return (
                        <div key={sec.key} className="sn-journal-picker-group">
                          <div className="sn-journal-picker-group-head">
                            <span className="sn-journal-picker-group-name">
                              {sec.systemKind === "notes" ? (
                                <IconFolderNotes size={13} />
                              ) : (
                                <IconFolder size={13} />
                              )}
                              <span>{sec.label}</span>
                            </span>
                            <button
                              type="button"
                              className="sn-journal-link-action"
                              disabled={isRunningTurn}
                              onClick={() => toggleFolderSourcesSelection(sec.items)}
                            >
                              {allChecked ? "取消本组" : "全选本组"}
                            </button>
                          </div>
                          <ul className="sn-journal-picker-list">
                            {sec.items.map((src) => {
                              const checked = selectedSources.some(
                                (entry) => entry.id === src.id,
                              )
                              const disabled =
                                isRunningTurn ||
                                (!checked && selectedSources.length >= MAX_SELECTED_SOURCES)
                              return (
                                <li key={src.id} className="sn-journal-picker-item">
                                  <label className="sn-journal-picker-label">
                                    <input
                                      type="checkbox"
                                      checked={checked}
                                      disabled={disabled}
                                      onChange={() => toggleSourceSelection(src)}
                                    />
                                    <span className="sn-journal-picker-filename">
                                      {src.filename}
                                    </span>
                                    <span className="sn-journal-picker-version sn-mono">
                                      v{src.version}
                                    </span>
                                  </label>
                                </li>
                              )
                            })}
                            </ul>
                          </div>
                        )
                    })}
                      </div>
                    )}
                  </>
                )}

                {showVisualReviewOption && (
                  <div className="sn-composer-popover-section">
                    <label
                      className={`sn-journal-visual-toggle${
                        visualReviewEnabled ? " is-active" : ""
                      }${selectedSources.length === 0 ? " is-disabled" : ""}`}
                      title="涉及所选 PPT/Word 课件里的内嵌图表时，一并将原图发给模型查看（最多 2 张）"
                    >
                      <input
                        type="checkbox"
                        checked={visualReviewEnabled}
                        disabled={isRunningTurn || selectedSources.length === 0}
                        onChange={(e) => {
                          setVisualConsent(e.target.checked ? visualScope : null)
                          setComposerError(null)
                        }}
                      />
                      <span>同时查看课件原图</span>
                    </label>
                  </div>
                )}

                {(provider === "responses" || provider === "hub") && (
                  <div className="sn-composer-popover-section">
                    <button
                      type="button"
                      className="sn-composer-fold-toggle"
                      aria-expanded={retrievalExpanded}
                      onClick={() => setRetrievalExpanded((v) => !v)}
                    >
                      <span>
                        检索策略 ·{" "}
                        {RETRIEVAL_STRATEGY_OPTIONS.find((o) => o.id === retrievalStrategy)?.label ?? "智能路由"}
                      </span>
                      <IconChevronDown
                        size={13}
                        className={retrievalExpanded ? "is-rotated" : ""}
                      />
                    </button>
                    {retrievalExpanded && (
                      <div
                        className="sn-journal-mode-group sn-composer-seg-full"
                        role="radiogroup"
                        aria-label="资料检索策略"
                        style={{ marginTop: 6 }}
                      >
                        {RETRIEVAL_STRATEGY_OPTIONS.map((opt) => {
                          const checked = retrievalStrategy === opt.id
                          return (
                            <button
                              key={opt.id}
                              type="button"
                              role="radio"
                              aria-checked={checked}
                              disabled={isRunningTurn}
                              className={`sn-journal-mode-btn${checked ? " is-active" : ""}`}
                              onClick={() => setRetrievalStrategy(opt.id)}
                            >
                              {opt.label}
                            </button>
                          )
                        })}
                      </div>
                    )}
                  </div>
                )}
                  </>
                )}
              </ChatSheet>
            )}

            {openMenu === "tools" && (
              <ChatSheet dismiss={() => setOpenMenu(null)}
                id={toolsMenuId}
                className="sn-composer-popover sn-composer-popover-left sn-composer-toolbox-popover"
                role="dialog"
                aria-label="可视化与学习工具箱"
              >
                <div className="sn-composer-popover-head">
                  <span className="sn-composer-popover-title">可视化与学习工具箱</span>
                  <button
                    type="button"
                    className="sn-journal-chip-remove"
                    aria-label="关闭工具箱"
                    onClick={() => setOpenMenu(null)}
                  >
                    ×
                  </button>
                </div>

                {!hasLiveProvider && (
                  <p className="sn-composer-popover-hint" style={{ margin: "0 0 8px" }}>
                    请先配置可用模型，再使用以下可视化与教学模式。
                  </p>
                )}

                <div className="sn-composer-popover-block">
                      <span className="sn-composer-popover-label">可视化与互动组件（本轮生效，可多选）</span>
                      <div className="sn-toolbox-grid">
                        {VISUAL_TOOL_CARDS.map((item) => {
                          const armed = manualAidTriggers.has(item.kind)
                          const ToolIcon =
                            item.kind === "diagram"
                              ? GitFork
                              : item.kind === "chart"
                                ? TrendingUp
                                : item.kind === "interactive"
                                  ? SlidersHorizontal
                                  : item.kind === "quiz"
                                    ? CheckSquare
                                    : item.kind === "flashcards"
                                      ? Layers
                                      : Compass
                          return (
                            <button
                              key={item.kind}
                              type="button"
                              data-testid={`toolbox-aid-${item.kind}`}
                              className={`sn-toolbox-card${armed ? " is-armed" : ""}`}
                              aria-pressed={armed}
                              disabled={isRunningTurn}
                              onClick={() => toggleManualAidTrigger(item.kind)}
                            >
                              <div className="sn-toolbox-card-head">
                                <ToolIcon size={14} className="sn-toolbox-card-icon" aria-hidden="true" />
                                <span className="sn-toolbox-card-title">{item.label}</span>
                                {armed && <Check size={13} className="sn-toolbox-card-check" aria-hidden="true" />}
                              </div>
                              <span className="sn-toolbox-card-hint">{item.hint}</span>
                            </button>
                          )
                        })}
                      </div>
                    </div>

                    <div className="sn-composer-popover-section">
                      <span className="sn-composer-popover-label">图文风格</span>
                      <div
                        className="sn-journal-mode-group sn-composer-seg-full"
                        role="radiogroup"
                        aria-label="图文风格"
                        style={{ marginTop: 6 }}
                      >
                        {VISUAL_STYLE_OPTIONS.map((opt) => {
                          const checked = visualStyleOverride === opt.id
                          return (
                            <button
                              key={opt.id}
                              type="button"
                              role="radio"
                              aria-checked={checked}
                              disabled={isRunningTurn}
                              title={opt.hint}
                              className={`sn-journal-mode-btn${checked ? " is-active" : ""}`}
                              onClick={() => setVisualStyleOverride(opt.id)}
                            >
                              {opt.label}
                            </button>
                          )
                        })}
                      </div>
                    </div>

                    <div className="sn-composer-popover-section">
                      <span className="sn-composer-popover-label">教学模式（本轮生效）</span>
                      <div
                        className="sn-toolbox-intent-grid"
                        role="radiogroup"
                        aria-label="本轮学习意图"
                      >
                        {TURN_INTENT_OPTIONS.map((opt) => {
                          const checked = turnIntent === opt.id
                          return (
                            <button
                              key={opt.id}
                              type="button"
                              role="radio"
                              aria-checked={checked}
                              disabled={isRunningTurn}
                              className={`sn-toolbox-intent-card${checked ? " is-active" : ""}`}
                              onClick={() => setTurnIntent(opt.id)}
                            >
                              <span className="sn-toolbox-intent-title">{opt.label}</span>
                              <span className="sn-toolbox-intent-hint">{opt.hint}</span>
                            </button>
                          )
                        })}
                      </div>
                    </div>

                    {availableExtraSkills.length > 0 && (
                      <div className="sn-composer-popover-section">
                        <span className="sn-composer-popover-label">
                          本轮叠加 Skill（默认关，最多选 2 个）
                        </span>
                        <div className="sn-toolbox-skill-pills" role="group" aria-label="本轮叠加 Skill">
                          {availableExtraSkills.slice(0, 8).map((skill) => {
                            const active = turnExtraSkillIds.includes(skill.id)
                            return (
                              <button
                                key={skill.id}
                                type="button"
                                data-testid={`toolbox-skill-${skill.slug}`}
                                aria-pressed={active}
                                disabled={
                                  isRunningTurn || (!active && turnExtraSkillIds.length >= 2)
                                }
                                title={skill.description}
                                className={`sn-toolbox-skill-pill${active ? " is-active" : ""}`}
                                onClick={() =>
                                  setTurnExtraSkillIds((prev) =>
                                    prev.includes(skill.id)
                                      ? prev.filter((x) => x !== skill.id)
                                      : [...prev.slice(0, 1), skill.id],
                                  )
                                }
                              >
                                <span>{skill.icon}</span>
                                <span>{skill.name}</span>
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}
              </ChatSheet>
            )}

            {openMenu === "model" && (
              <ChatSheet dismiss={() => setOpenMenu(null)}
                id={modelMenuId}
                className="sn-composer-popover sn-composer-popover-right"
                role="dialog"
                aria-label="回答通道与模型设置"
              >
                <div className="sn-composer-popover-head">
                  <span className="sn-model-heading"><Cpu size={18}/>选择模型</span>
                  <button
                    type="button"
                    className="sn-journal-chip-remove"
                    aria-label="关闭模型菜单"
                    onClick={() => setOpenMenu(null)}
                  >
                    ×
                  </button>
                </div>

                <div className="sn-composer-popover-block">
                  <span className="sn-composer-popover-label">回答通道</span>
                  <div
                    className="sn-journal-mode-group sn-composer-seg-full"
                    role="radiogroup"
                    aria-label="回答通道"
                  >
                    {MODEL_CAMP_OPTIONS.map((option) => {
                      const checked = visibleCamp === option.id
                      return (
                        <button
                          key={option.id}
                          type="button"
                          role="radio"
                          aria-checked={checked}
                          data-testid={`model-camp-${option.id}`}
                          disabled={isRunningTurn}
                          className={`sn-journal-mode-btn${checked ? " is-active" : ""}`}
                          onClick={() => handleSwitchModelCamp(option.id)}
                        >
                          {option.label}
                        </button>
                      )
                    })}
                  </div>
                </div>

                {(() => {
                  const showCodexOption =
                    visibleCamp === "subscription_cli" &&
                    (responsesAvailable || provider === "responses")
                  const hasCampProviders =
                    showCodexOption || campHubProviders.length > 0
                  const showingHubControls =
                    provider === "hub" &&
                    activeHubProvider !== null &&
                    campHubProviders.some((p) => p.id === activeHubProvider.id)

                  if (!hasCampProviders) {
                    return (
                      <div className="sn-composer-popover-section">
                        <div className="sn-hub-empty-camp" data-testid="model-camp-empty" role="status">
                          <p>
                            {visibleCamp === "subscription_cli"
                              ? remote
                                ? isPersonalCloud()
                                  ? "当前尚未启用订阅套餐或本机 Antigravity CLI 共享。可在电脑单机模式设置中开启共享，或切换至「API 服务」。"
                                  : "当前尚未配置订阅套餐（Coding Plan）。可前往「设置 → 模型与厂商」添加编程套餐，或切换至「API 服务」。"
                                : "尚未接入本机 CLI、Codex 官方订阅或编程套餐。可前往「设置 → 模型与厂商」一键接入 Antigravity CLI (agy) 或完成 Codex 订阅授权。"
                              : "尚未启用任何 API 服务商。可前往「设置 → 模型与厂商」添加 Google Gemini、OpenRouter、DeepSeek 等 API 服务。"}
                          </p>
                          {navigation && (
                            <button
                              type="button"
                              className="sn-btn sn-btn-secondary"
                              onClick={() => {
                                setOpenMenu(null)
                                navigation.manageModels()
                              }}
                            >
                              前往模型与厂商设置
                            </button>
                          )}
                        </div>
                      </div>
                    )
                  }

                  return (
                    <div className="sn-composer-popover-section">
                      <div className="sn-hub-model-picker" data-testid="hub-model-picker">
                        <div className="sn-hub-picker-group">
                          <span className="sn-composer-popover-label">
                            {visibleCamp === "subscription_cli" ? "订阅与本机 CLI" : "API 模型服务商"}
                          </span>
                          <div
                            className="sn-hub-provider-list"
                            role="listbox"
                            aria-label={visibleCamp === "subscription_cli" ? "选择订阅或本机 CLI" : "选择 API 模型厂商"}
                          >
                            {showCodexOption && (
                              <button
                                type="button"
                                role="option"
                                data-testid="sub-provider-codex"
                                aria-selected={provider === "responses"}
                                disabled={isRunningTurn || (!responsesAvailable && provider !== "responses")}
                                className={`sn-hub-provider-opt${provider === "responses" ? " is-active" : ""}`}
                                onClick={selectCodexSubscriptionInPicker}
                              >
                                <ProviderBrandIcon presetId="codex_siwc" size={15} />
                                <span className="sn-hub-provider-opt-name">Codex 官方订阅</span>
                                {modelCatalog?.models.length ? (
                                  <span className="sn-hub-provider-opt-count">{modelCatalog.models.length}</span>
                                ) : null}
                                <span className="sn-hub-provider-opt-tag is-sub">
                                  {responsesAvailable ? "官方订阅" : "未授权"}
                                </span>
                              </button>
                            )}
                            {campHubProviders.map((p) => {
                              const active = provider === "hub" && activeHubProvider?.id === p.id
                              const enabledTextModels = p.models.filter((m) => isProviderChatModel(p, m))
                              return (
                                <button
                                  key={p.id}
                                  type="button"
                                  role="option"
                                  data-testid={`hub-provider-opt-${p.id}`}
                                  aria-selected={active}
                                  disabled={isRunningTurn}
                                  className={`sn-hub-provider-opt${active ? " is-active" : ""}`}
                                  onClick={() => selectHubProviderInPicker(p)}
                                >
                                  <ProviderBrandIcon presetId={p.preset_id} protocol={p.protocol} size={15} />
                                  <span className="sn-hub-provider-opt-name">{p.name}</span>
                                  <span className="sn-hub-provider-opt-count">{enabledTextModels.length}</span>
                                  {p.protocol === "local_cli" ? (
                                    <span className="sn-hub-provider-opt-tag is-cli">本机 CLI</span>
                                  ) : isSubscriptionOrCliProvider(p) ? (
                                    <span className="sn-hub-provider-opt-tag is-plan">订阅套餐</span>
                                  ) : (
                                    <span className="sn-hub-provider-opt-tag">API</span>
                                  )}
                                </button>
                              )
                            })}
                          </div>
                        </div>

                        {visibleCamp === "subscription_cli" && provider === "responses" ? (
                          <ModelSelectorBar
                            provider={provider}
                            responsesAvailable={responsesAvailable}
                            catalog={modelCatalog}
                            loadingCatalog={loadingCatalog}
                            conversationDefaultModel={convDefaultModel ?? (subscriptionSlot || null)}
                            conversationDefaultEffort={convDefaultEffort}
                            selectedModel={selectedSubscriptionModel ?? draftSubscriptionModel}
                            selectedEffort={selectedEffort}
                            savingDefault={savingModelDefault}
                            disabled={isRunningTurn}
                            variant="popover"
                            onEnsureCatalog={() => loadModelCatalog(false)}
                            onSelectModel={(slug) => {
                              userTouchedModelRef.current = true
                              setExplicitSubscription(true)
                              setUnconfirmedDraft(false)
                              userTouchedProviderRef.current = true
                              const nextModel = slug || null
                              setDraftSubscriptionModel(null)
                              setSelectedModel(nextModel)
                              const target = modelCatalog?.models.find((m) => m.slug === slug)
                              let nextEffort = selectedEffort
                              if (
                                target &&
                                selectedEffort &&
                                !target.reasoning_efforts.includes(selectedEffort)
                              ) {
                                nextEffort = "auto"
                                setSelectedEffort(nextEffort)
                              }
                              persistGlobalProviderModel({
                                default_provider: provider,
                                default_model: nextModel ?? "",
                                default_reasoning_effort: nextEffort ?? "",
                              })
                              setComposerError(null)
                            }}
                            onSelectEffort={(effort) => {
                              userTouchedModelRef.current = true
                              const nextEffort = effort || null
                              setSelectedEffort(nextEffort)
                              persistGlobalProviderModel({
                                default_provider: provider,
                                default_model: (selectedModel ?? convDefaultModel) ?? "",
                                default_reasoning_effort: nextEffort ?? "",
                              })
                              setComposerError(null)
                            }}
                            onSaveAsConversationDefault={() =>
                              void handleSaveConversationModelDefault()
                            }
                            onResetToConversationDefault={() => {
                              setDraftSubscriptionModel(null)
                              setSelectedModel(null)
                              setSelectedEffort(null)
                            }}
                            onRefreshCatalog={() => loadModelCatalog(true)}
                          />
                        ) : showingHubControls ? (
                          <>
                            <div className="sn-hub-picker-group">
                              <span className="sn-composer-popover-label">
                                {hubModelSearch.trim() ? "当前阵营搜索结果" : "已启用文本模型"}（{modelOptions.length}）
                              </span>
                              <div className="sn-hub-model-search">
                                <Search size={16}/>
                                <input type="search" value={hubModelSearch} onChange={e => setHubModelSearch(e.target.value)}
                                  placeholder="搜索模型或厂商" aria-label="搜索模型或厂商" />
                              </div>
                              {!modelOptions.length && <p role="status">没有匹配的已启用模型</p>}
                              <div className="sn-hub-model-list" role="listbox" aria-label="选择厂商模型">
                                {modelOptions.map(({ platform, model: m }) => {
                                    const isSelected = activeHubProvider?.id === platform.id && activeHubModelEntry?.id === m.id
                                    return (
                                      <button
                                        key={JSON.stringify([platform.id, m.id])}
                                        type="button"
                                        role="option"
                                        data-testid={`hub-model-opt-${m.id}`}
                                        aria-selected={isSelected}
                                        disabled={isRunningTurn}
                                        className={`sn-hub-model-opt${isSelected ? " is-active" : ""}`}
                                        onClick={() => {
                                          userTouchedProviderRef.current = true
                                          userTouchedModelRef.current = true
                                          setPickerCampOverride(null)
                                          setDraftChannel(undefined)
                                          setDraftRevision(undefined)
                                          setUnconfirmedDraft(false)
                                          setPreferredProvider("hub")
                                          setSelectedHubProviderId(platform.id)
                                          setSelectedModel(m.id)
                                          setComposerError(null)
                                          const nextEff =
                                            m.reasoning_efforts.length > 0
                                              ? selectedEffort === "auto" ||
                                                (selectedEffort && m.reasoning_efforts.includes(selectedEffort))
                                                ? selectedEffort
                                                : "auto"
                                              : null
                                          setSelectedEffort(nextEff)
                                          persistGlobalProviderModel({
                                            default_provider: "hub",
                                            default_provider_id: platform.id,
                                            default_model: m.id,
                                            default_reasoning_effort: nextEff ?? "",
                                          })
                                          setOpenMenu(null)
                                        }}
                                      >
                                        <ModelOption model={m}
                                          presetId={platform.preset_id}
                                          protocol={platform.protocol}
                                          vendor={m.vendor}
                                          modelId={m.id}
                                          size={20}
                                        >
                                        <span className="sn-hub-model-opt-name" title={m.id}>
                                          {hubModelSearch.trim() && platform.name !== m.display_name && `${platform.name} / `}{modelLabel(m.display_name || m.id)}
                                        </span>
                                        </ModelOption>
                                        {isSelected && <Check size={13} className="sn-hub-model-opt-check" />}
                                      </button>
                                    )
                                  })}
                              </div>
                            </div>

                            {activeHubModelEntry && activeHubModelEntry.reasoning_efforts.length > 0 && (() => {
                              const rawEffs = activeHubModelEntry.reasoning_efforts
                              const allowedEffs = ["auto", ...rawEffs.filter(e=>e!=="auto"&&e!=="default")]
                              const currentEff = hubEffort==="default"?"auto":hubEffort??"auto"
                              const effortOptions = allowedEffs.map((eff) => {
                                const label = formatReasoningEffortLabel(eff)
                                return { value: eff, label, shortLabel: label }
                              })
                              return (
                                <div className="sn-hub-picker-group">
                                  <span className="sn-composer-popover-label">
                                    {effortTitle(activeHubProvider?.preset_id,activeHubModelEntry.id,rawEffs)}
                                  </span>
                                  <NotchSlider
                                    compact
                                    options={effortOptions}
                                    value={currentEff}
                                    disabled={isRunningTurn}
                                    ariaLabel="选择模型推理强度"
                                    testId="hub-reasoning-effort-group"
                                    onChange={(eff) => {
                                      setSelectedEffort(eff)
                                      persistGlobalProviderModel({
                                        default_provider: "hub",
                                        default_provider_id: activeHubProvider?.id ?? "",
                                        default_model: activeHubModelEntry.id,
                                        default_reasoning_effort: eff,
                                      })
                                    }}
                                  />
                                </div>
                              )
                            })()}

                            <details className="sn-hub-gen-params" data-testid="hub-generation-params">
                              <summary>
                                <span>高级参数</span>
                                <span className="sn-hub-gen-tag">
                                  {turnGenParams.preset === "balanced"
                                    ? "均衡默认"
                                    : turnGenParams.preset === "precise"
                                      ? "严谨 0.2"
                                      : turnGenParams.preset === "creative"
                                        ? "启发 0.8"
                                        : `自定义${turnGenParams.temperature != null ? ` T=${turnGenParams.temperature}` : ""}`}
                                </span>
                              </summary>
                              <div className="sn-hub-gen-body">
                                <div className="sn-journal-mode-group sn-composer-seg-full">
                                  {(
                                    [
                                      { id: "balanced", label: "默认" },
                                      { id: "precise", label: "严谨" },
                                      { id: "creative", label: "启发" },
                                      { id: "custom", label: "自定义" },
                                    ] as Array<{ id: GenerationPreset; label: string }>
                                  ).map((opt) => (
                                    <button
                                      key={opt.id}
                                      type="button"
                                      className={`sn-journal-mode-btn${turnGenParams.preset === opt.id ? " is-active" : ""}`}
                                      onClick={() =>
                                        setTurnGenParams((prev) => ({
                                          ...prev,
                                          preset: opt.id,
                                          ...(opt.id === "precise"
                                            ? { temperature: 0.2, top_p: 0.9 }
                                            : opt.id === "creative"
                                              ? { temperature: 0.8, top_p: 0.95 }
                                              : opt.id === "balanced"
                                                ? { temperature: null, top_p: null, top_k: null }
                                                : {}),
                                        }))
                                      }
                                    >
                                      {opt.label}
                                    </button>
                                  ))}
                                </div>
                                <div className="sn-hub-gen-grid">
                                  <label>
                                    <span>温度</span>
                                    <input
                                      type="number"
                                      min={0}
                                      max={2}
                                      step={0.1}
                                      placeholder="自动"
                                      value={turnGenParams.temperature ?? ""}
                                      onChange={(e) =>
                                        setTurnGenParams((prev) => ({
                                          ...prev,
                                          preset: "custom",
                                          temperature: e.target.value === "" ? null : Number(e.target.value),
                                        }))
                                      }
                                    />
                                  </label>
                                  <label>
                                    <span>Top-P</span>
                                    <input
                                      type="number"
                                      min={0.05}
                                      max={1}
                                      step={0.05}
                                      placeholder="自动"
                                      value={turnGenParams.top_p ?? ""}
                                      onChange={(e) =>
                                        setTurnGenParams((prev) => ({
                                          ...prev,
                                          preset: "custom",
                                          top_p: e.target.value === "" ? null : Number(e.target.value),
                                        }))
                                      }
                                    />
                                  </label>
                                  <label>
                                    <span>Top-K</span>
                                    <input
                                      type="number"
                                      min={1}
                                      max={200}
                                      step={1}
                                      placeholder="自动"
                                      value={turnGenParams.top_k ?? ""}
                                      onChange={(e) =>
                                        setTurnGenParams((prev) => ({
                                          ...prev,
                                          preset: "custom",
                                          top_k: e.target.value === "" ? null : Math.round(Number(e.target.value)),
                                        }))
                                      }
                                    />
                                  </label>
                                  <label>
                                    <span>Max Tok</span>
                                    <input
                                      type="number"
                                      min={256}
                                      max={65536}
                                      step={256}
                                      placeholder="自动"
                                      value={turnGenParams.max_tokens ?? ""}
                                      onChange={(e) =>
                                        setTurnGenParams((prev) => ({
                                          ...prev,
                                          max_tokens: e.target.value === "" ? null : Math.round(Number(e.target.value)),
                                        }))
                                      }
                                    />
                                  </label>
                                </div>
                              </div>
                            </details>
                          </>
                        ) : null}
                      </div>
                    </div>
                  )
                })()}
                <footer className="sn-model-foot">
                  {navigation && <button type="button" className="sn-home-action" onClick={() => {
                    setOpenMenu(null)
                    navigation.manageModels()
                  }}>管理模型与厂商</button>}
                  <button type="button" className="sn-btn sn-btn-secondary" onClick={() => setOpenMenu(null)}>完成</button>
                </footer>
              </ChatSheet>
            )}

            {hasComposerChips && (
              <div className="sn-composer-chips-strip">
                {mode !== "free" && selectedSources.length > 0 && (
                  <div
                    className="sn-journal-selected-chips"
                    aria-label="本次选中的资料"
                  >
                    {(selectedSources.length > 3
                      ? selectedSources.slice(0, 2)
                      : selectedSources
                    ).map((src) => (
                      <span key={src.id} className="sn-journal-source-chip">
                        <span className="sn-journal-source-chip-name" title={src.filename}>
                          {src.filename}
                        </span>
                        <button
                          type="button"
                          className="sn-journal-chip-remove"
                          disabled={isRunningTurn}
                          aria-label={`移除资料 ${src.filename}`}
                          onClick={() => removeSelectedSource(src.id)}
                        >
                          ×
                        </button>
                      </span>
                    ))}
                    {selectedSources.length > 3 && (
                      <button
                        type="button"
                        className="sn-composer-more-sources-chip"
                        title={selectedSources
                          .slice(2)
                          .map((s) => s.filename)
                          .join("、")}
                        onClick={() => setOpenMenu((m) => (m === "sources" ? null : "sources"))}
                      >
                        +{selectedSources.length - 2} 份资料
                      </button>
                    )}
                  </div>
                )}

                {visualReviewEnabled && (
                  <span className="sn-composer-feature-chip">
                    <span>查看课件原图</span>
                    <button
                      type="button"
                      className="sn-journal-chip-remove"
                      disabled={isRunningTurn}
                      aria-label="取消同时查看课件原图"
                      onClick={() => setVisualConsent(null)}
                    >
                      ×
                    </button>
                  </span>
                )}

                {Array.from(manualAidTriggers).map((kind) => {
                  const found = VISUAL_TOOL_CARDS.find((c) => c.kind === kind)
                  const chipLabel = found ? found.shortLabel : kind
                  return (
                    <span key={kind} className="sn-composer-feature-chip">
                      <span>{chipLabel}</span>
                      <button
                        type="button"
                        className="sn-journal-chip-remove"
                        disabled={isRunningTurn}
                        aria-label={`取消本次${chipLabel}`}
                        onClick={() => toggleManualAidTrigger(kind)}
                      >
                        ×
                      </button>
                    </span>
                  )
                })}

                {visualStyleOverride !== "auto" && (
                  <span className="sn-composer-feature-chip">
                    <span>
                      {VISUAL_STYLE_OPTIONS.find((o) => o.id === visualStyleOverride)?.label}
                    </span>
                    <button
                      type="button"
                      className="sn-journal-chip-remove"
                      disabled={isRunningTurn}
                      aria-label="恢复智能配图风格"
                      onClick={() => setVisualStyleOverride("auto")}
                    >
                      ×
                    </button>
                  </span>
                )}

                {turnIntent !== "auto" && (
                  <span className="sn-composer-feature-chip is-intent-chip">
                    <span>
                      {TURN_INTENT_OPTIONS.find((o) => o.id === turnIntent)?.shortLabel ?? turnIntent}
                    </span>
                    <button
                      type="button"
                      className="sn-journal-chip-remove"
                      disabled={isRunningTurn}
                      aria-label="恢复日常问答"
                      onClick={() => setTurnIntent("auto")}
                    >
                      ×
                    </button>
                  </span>
                )}

                {turnExtraSkillIds.map((sid) => {
                  const sk = availableExtraSkills.find((x) => x.id === sid)
                  if (!sk) return null
                  return (
                    <span
                      key={sid}
                      className="sn-composer-feature-chip"
                      data-testid={`composer-skill-chip-${sk.slug}`}
                    >
                      <span>
                        {sk.icon} {sk.name}
                      </span>
                      <button
                        type="button"
                        className="sn-journal-chip-remove"
                        disabled={isRunningTurn}
                        aria-label={`取消叠加 ${sk.name}`}
                        onClick={() =>
                          setTurnExtraSkillIds((prev) => prev.filter((x) => x !== sid))
                        }
                      >
                        ×
                      </button>
                    </span>
                  )
                })}
              </div>
            )}

            {examSelection && <div className="sn-composer-chips-strip" data-testid="composer-exam-selection">
              <span className="sn-composer-feature-chip">{"kind" in examSelection
                ? examSelection.kind === "quiz" ? "测验题 · 1 题" : "错题本 · 1 题"
                : `试卷选题 · ${examSelection.question_ids.length} 题`}</span>
              {examSelection.include_answers && <span className="sn-composer-feature-chip">含参考答案</span>}
              {examSelection.screenshots && <button type="button" className="sn-composer-feature-chip" onClick={() => {
                setExamDraft({ scope: examScope, value: { ...examSelection, screenshots: false } })
              }}>附图 · 移除截图</button>}
              <button type="button" className="sn-composer-feature-chip" onClick={() => setExamDraft(null)}>移除试题</button>
              {examSelection.screenshots && provider === "hub" && activeHubModelEntry?.supports_vision === false && (
                <span role="status">当前模型仅支持文本，请切换模型或移除截图。</span>
              )}
              {"previewMarkdown" in examSelection && <details className="sn-study-composer-attachment">
                <summary>预览试题</summary>
                <div className="sn-study-attachment-preview"><SafeMarkdownContent content={examSelection.previewMarkdown} /></div>
              </details>}
            </div>}
            {hasBackupNoticeBanner && (
              <BackupNoticeSlot
                visible={backupNoticeState.visible}
                persistent={isPersistentBackupNotice}
                paused={backupNoticeState.paused}
                runId={backupNoticeState.runId}
                onDismiss={backupNoticeState.dismiss}
                onPause={backupNoticeState.pause}
                onResume={backupNoticeState.resume}
              >
                {hasPendingImageAttachment && needsImageHelper && (imageHelper
                  ? `图片将交由「${imageHelper.provider_name} · ${imageHelper.model}」识图转写。`
                  : "未找到可用的看图模型，请重新选择。")}
                {imageBackupNotice}
                {hasPendingImageAttachment && !needsImageHelper && backup && imageHelper &&
                  `备用模型无法看图时，可能交由「${imageHelper.provider_name} · ${imageHelper.model}」转写。`}
              </BackupNoticeSlot>
            )}
            {pendingAttachments.length > 0 && (
              <div
                className="sn-composer-temp-attachments"
                data-testid="composer-pending-attachments"
                aria-label="本轮临时附件"
              >
                {pendingAttachments.map(currentAttachment).map((att) =>
                  att.kind === "image" && att.preview_url ? (
                    <div key={att.id} className="sn-composer-temp-img-card">
                      <button
                        type="button"
                        className="sn-composer-temp-img-btn"
                        title={`点击放大预览：${att.filename}`}
                        onClick={() =>
                          setZoomedImage({ url: att.preview_url!, filename: att.filename })
                        }
                      >
                        <WorkspaceImage
                          src={att.preview_url}
                          alt={att.filename}
                          className="sn-composer-temp-img"
                        />
                      </button>
                      <button
                        type="button"
                        className="sn-composer-temp-remove"
                        disabled={isRunningTurn || attachmentsBusy || Boolean(failedRemoval && failedRemoval !== att.id)}
                        aria-label={`移除图片 ${att.filename}`}
                        onClick={() => void handleRemovePendingAttachment(att.id)}
                      >
                        ×
                      </button>
                    </div>
                  ) : (
                    <div key={att.id} className="sn-composer-temp-doc-chip">
                      <FileText size={13} />
                      <span className="sn-composer-temp-doc-name" title={att.filename}>
                        {att.filename}
                      </span>
                      {att.large_document_hint && !att.saved_source_id && (
                        <button
                          type="button"
                          className="sn-journal-link-action"
                          onClick={() => void handleSaveAttachmentToSources(att.id)}
                        >
                          文档较长·存入资料库
                        </button>
                      )}
                      <button
                        type="button"
                        className="sn-journal-chip-remove"
                        disabled={isRunningTurn || attachmentsBusy || Boolean(failedRemoval && failedRemoval !== att.id)}
                        aria-label={`移除文档 ${att.filename}`}
                        onClick={() => void handleRemovePendingAttachment(att.id)}
                      >
                        ×
                      </button>
                    </div>
                  ),
                )}
              </div>
            )}

            {(navigation?.mobile || navigation?.forge) && <div className="fusion-model">
          {navigation?.mobile && modelButton}
          {navigation?.mobile && showBackupPeekButton && backup && (
            <BackupModelPeekButton
              providerName={backup.provider_name}
              modelName={backup.model}
              noticeText={imageBackupNotice}
              disabled={isRunningTurn}
            />
          )}
          {navigation?.mobile && <button className="sn-icon-btn" aria-label="更多对话操作" type="button" onClick={()=>setThreadActions(true)}><MoreHorizontal size={19}/></button>}
          {navigation?.forge && <button type="button" className="sn-icon-btn" aria-label="带入当前资料新建 Forge"
            onClick={() => navigation.forge?.(mode === "free" ? [] : selectedSources.map(s => s.id))}><Sparkles size={17}/></button>}
            </div>}
            <div className="sn-composer-editor">
              <textarea
                aria-describedby={ghost ? ghostId : undefined}
                onCompositionStart={() => setComposing(true)}
                onCompositionEnd={() => setComposing(false)}
                onBlur={() => setComposing(false)}
                ref={composerInputRef}
                className="sn-journal-composer-input"
                aria-label="输入课程问题"
                placeholder={ghost || composing ? "" : effective.messages.length ? "继续提问，或输入 / 选择工具" : "输入课程问题，或粘贴题目图片"}
                rows={1}
                disabled={!notebookId || !conversationId || isRunningTurn}
                value={questionInput}
                onChange={(e) => {
                  setQuestionInput(e.target.value)
                  if (composerError) setComposerError(null)
                }}
                onPaste={handleComposerPaste}
                onKeyDown={handleTextareaKeyDown}
              />

              {ghost && (
                <div className="sn-composer-ghost" role="group" aria-label="建议追问" id={ghostId}>
                  <SafePlainMathContent as="span" content={ghost.text} />
                  <button type="button" tabIndex={-1} aria-label="补全建议追问" title="按 Tab 或点击补全，编辑后再发送"
                    onMouseDown={event => event.preventDefault()} onClick={completeFollowup}>Tab 补全</button>
                </div>
              )}
            </div>

            {questionLength > MAX_QUESTION_CHARS - 200 && (
              <span
                className={`sn-journal-char-count sn-mono${
                  questionLength > MAX_QUESTION_CHARS ? " is-over" : ""
                }`}
              >
                {questionLength}/{MAX_QUESTION_CHARS}
              </span>
            )}

            <div className="sn-composer-bar">
              <div className="sn-composer-bar-left">
                <button
                  type="button"
                  data-testid="composer-attach-trigger"
                  className={`sn-composer-icon-btn${pendingAttachments.length > 0 ? " has-selection" : ""}`}
                  aria-label="上传临时题目图片或文档（最多 9 张图、3 份文档）"
                  disabled={isRunningTurn || sendBlockedByAttachments || !notebookId}
                  title="点击或拖入图片、PDF、DOCX、PPTX 或文本（最多 9 张图、3 份文档）"
                  onClick={event => navigation?.mobile ? setAttachMenu(event.currentTarget.getBoundingClientRect()) : chatAttachInputRef.current?.click()}
                >
                  <Plus size={17} />
                  {pendingAttachments.length > 0 && (
                    <span className="sn-composer-badge-count sn-mono">
                      {pendingAttachments.length}
                    </span>
                  )}
                </button>

                <button
                  type="button"
                  data-testid="composer-sources-trigger"
                  data-count={mode === "free" ? undefined : selectedSources.length || undefined}
                  className={`sn-composer-pill-btn${
                    openMenu === "sources" ? " is-open" : ""
                  }${selectedSources.length > 0 && mode !== "free" ? " has-selection" : ""}`}
                  aria-label={
                    mode === "free"
                      ? "选择资料与回答依据（当前自由问答）"
                      : selectedSources.length > 0
                        ? `选择资料 (${selectedSources.length}) · ${modeShortLabel}`
                        : `选择资料 · ${modeShortLabel}`
                  }
                  aria-expanded={openMenu === "sources"}
                  aria-controls={pickerId}
                  disabled={isRunningTurn}
                  title="选择参考的课程资料、切换回答依据（仅限资料/智能混合/自由问答）与检索策略"
                  onClick={() =>
                    setOpenMenu((prev) => (prev === "sources" ? null : "sources"))
                  }
                >
                  <BookOpen size={14} />
                  <span>{mode === "free" ? "自由问答" : "资料"}</span>
                  {mode !== "free" && (
                    <span className="sn-composer-mode-tag">
                      {selectedSources.length > 0
                        ? `${mode === "sources_only" ? "仅限" : "混合"} · ${selectedSources.length}`
                        : modeShortLabel}
                    </span>
                  )}
                </button>

                <WebToggle onConfigure={navigation?.manageSearch} singleTurn={singleTurn} choice={choice} selection={web} open={openMenu === "web"}
                  busy={isRunningTurn || composerLoading || hubLoadFailed}
                  onOpen={next => setOpenMenu(next ? "web" : null)}
                  onChange={(duration, target) => {
                    if (remote && !singleTurn) {
                      try {
                        const store = storage("localStorage")
                        if (duration === "always") store.setItem(consentKey, JSON.stringify([webScope,target]))
                        else store.removeItem(consentKey)
                      } catch { /* In-memory selection still works. */ }
                    }
                    setWebConsent({ scope: webScope, target, duration })
                    setComposerError(null)
                  }} />

                <button
                  type="button"
                  data-count={hasActiveTools?Math.max(1,manualAidTriggers.size):undefined}
                  data-testid="composer-tools-trigger"
                  className={`sn-composer-pill-btn${openMenu === "tools" ? " is-open" : ""}${hasActiveTools ? " is-intent-active" : ""}`}
                  aria-label="可视化与学习工具箱"
                  aria-expanded={openMenu === "tools"}
                  aria-controls={toolsMenuId}
                  disabled={isRunningTurn}
                  title="打开可视化与学习工具箱（结构图、函数图、交互实验室、自测、闪卡、图文风格与教学模式）"
                  onClick={() =>
                    setOpenMenu((prev) => (prev === "tools" ? null : "tools"))
                  }
                >
                  <Sparkles size={14} />
                  <span>工具</span>
                  {turnIntent !== "auto" && (
                    <span className="sn-composer-mode-tag">
                      {TURN_INTENT_OPTIONS.find((item) => item.id === turnIntent)?.shortLabel}
                    </span>
                  )}
                  {manualAidTriggers.size > 0 && (
                    <span className="sn-composer-pill-count sn-mono">
                      {manualAidTriggers.size}
                    </span>
                  )}
                  {hasActiveTools && manualAidTriggers.size === 0 && turnIntent === "auto" && (
                    <span className="sn-composer-dot" aria-hidden="true" />
                  )}
                </button>
              </div>

              <div className="sn-composer-bar-right">
                {!navigation?.mobile && modelButton}
                {!navigation?.mobile && showBackupPeekButton && backup && (
                  <BackupModelPeekButton
                    providerName={backup.provider_name}
                    modelName={backup.model}
                    noticeText={imageBackupNotice}
                    disabled={isRunningTurn}
                  />
                )}
                <ContextUsageControl
                  context={contextUsage}
                  compacting={compacting}
                  disabled={isRunningTurn}
                  open={openMenu === "context"}
                  onOpenChange={(next) => setOpenMenu(next ? "context" : null)}
                  onCompact={(keep) => void handleCompactContext(keep)}
                  onChangeTier={(tier) => void handleContextSettingsChange({ context_tier: tier })}
                  onToggleAutoCompact={(enabled) => void handleContextSettingsChange({ auto_compact_enabled: enabled })}
                  savingSettings={savingContextSettings}
                  settingsError={contextSettingsError}
                />

                {isRunningTurn ? (
                  <button
                    type="button"
                    className="sn-composer-send-btn is-stop"
                    disabled={activeTurn?.cancelling}
                    aria-label={activeTurn?.cancelling ? "停止中…" : "停止"}
                    title={activeTurn?.cancelling ? "停止中…" : "停止回答"}
                    onClick={() => void handleStopTurn()}
                  >
                    <IconStop size={12} />
                  </button>
                ) : (
                  <button
                    type="submit"
                    className="sn-composer-send-btn"
                    disabled={!notebookId || !conversationId || composerLoading || sendBlockedByAttachments}
                    aria-label="发送"
                    title={sendBlockedByAttachments ? "请先完成附件操作" : composerLoading ? COMPOSER_LOADING : "发送（Enter 发送，Shift+Enter 换行）"}
                    onClick={() => {
                      safeAnimate(
                        sendIconRef.current,
                        [
                          { transform: "translateY(0)" },
                          { transform: "translateY(2px)", offset: 0.25 },
                          { transform: "translateY(-4px)", opacity: 0.7 },
                          { transform: "translateY(0)", opacity: 1 },
                        ],
                        { duration: 280, easing: "cubic-bezier(0.22, 1, 0.36, 1)" },
                      )
                    }}
                  >
                    <span ref={sendIconRef} style={{ display: "inline-flex" }}>
                      <IconArrowUp size={16} />
                    </span>
                  </button>
                )}
              </div>
            </div>
          </div>
        </div>
      </form>
      {photos && <PhotoStudio key={conversationId} initial={photos}
        remaining={9-pendingAttachments.filter(a=>a.kind==="image").length}
        dismiss={()=>setPhotos(null)} confirm={handleUploadTempAttachments}/>}
      {attachMenu && <ChatSheet dismiss={()=>setAttachMenu(false)} className="fusion-attach" aria-label="添加附件"
        style={{left:Math.max(8,Math.min(innerWidth-180,attachMenu.left)),top:Math.max(8,attachMenu.top-112)}}>
        <button type="button" className="sn-btn" onClick={()=>{setAttachMenu(false);setPhotos([])}}><Camera size={19} color="#258b79" aria-hidden/>拍照</button>
        <button type="button" className="sn-btn" onClick={()=>{setAttachMenu(false);chatAttachInputRef.current?.click()}}><Paperclip size={19} color="#5086da" aria-hidden/>选择文件</button>
      </ChatSheet>}

      {saveNoteDraft && (
        <SaveToNoteDialog
          notebookId={notebookId}
          initialTitle={saveNoteDraft.title}
          markdown={saveNoteDraft.markdown}
          userQuestion={saveNoteDraft.userQuestion}
          attachments={saveNoteDraft.attachments}
          citations={saveNoteDraft.citations}
          webMessageId={saveNoteDraft.webMessageId}
          turns={saveNoteDraft.turns}
          onClose={() => setSaveNoteDraft(null)}
          onSaved={(note, saveMode, meta) => {
            const extras: string[] = []
            if (meta?.copiedImages) extras.push(`独立保存 ${meta.copiedImages} 张图片`)
            if (meta?.archivedSources) extras.push(`归档 ${meta.archivedSources} 份补充资料`)
            const suffix = extras.length > 0 ? `（${extras.join("，")}）` : ""
            setCompactNotice(
              saveMode === "create"
                ? `已新建本课程笔记「${note.title}」${suffix}。`
                : `已追加内容到笔记「${note.title}」${suffix}。`,
            )
            if (selectMode) {
              setSelectMode(false)
              setSelectedTurnIds(new Set())
            }
          }}
        />
      )}
      {exportDialogOpen && notebookId && conversationId && (
        <ExportConversationDialog
          notebookId={notebookId}
          conversationId={conversationId}
          conversationTitle={localTitle || conversationTitle || "课程对话"}
          allTurns={completedTurns}
          initialSelectedIds={exportInitialIds}
          onClose={() => setExportDialogOpen(false)}
          onExported={({ filename, turns: exportedCount }) => {
            setCompactNotice(`已发起保存 ${exportedCount} 轮问答 「${filename}」。`)
          }}
        />
      )}
      {mistakeModalTarget && notebookId && conversationId && (
        <ChatMistakeImportModal
          notebookId={notebookId}
          conversationId={conversationId}
          userMessageId={mistakeModalTarget.userMessageId}
          assistantMessageId={mistakeModalTarget.assistantMessageId}
          providerId={provider === "hub" ? activeHubProvider?.id ?? null : null}
          model={provider === "hub" ? activeHubModelEntry?.id ?? null : activeModelSlug}
          onClose={() => setMistakeModalTarget(null)}
          onSaved={({ added, existing, saveAs }) => {
            setMistakeModalTarget(null)
            const kindText = saveAs === "good" ? "好题库" : "错题本"
            setCompactNotice(
              added > 0
                ? `已提炼并收入${kindText}（新增 ${added} 题${existing > 0 ? `，已存在 ${existing} 题` : ""}），可前往右侧 Forge 错题本查看。`
                : `所选题目已在${kindText}中（共 ${existing} 题）。`,
            )
          }}
        />
      )}

      {zoomedImage && (
        <ChatImagePreview image={zoomedImage} onClose={() => setZoomedImage(null)} />
      )}
    </section>
  )
}

// Keep searchable source and the original copy/context actions in the DOM.
// Upgrade an old reply once, before it enters view. Never tear down an active
// selection, chart or code block when the user scrolls away and back.
function HistoryMarkdown({text,defer}:{text:string,defer:boolean}){
  const preview=useRef<HTMLDivElement>(null)
  const [ready,setReady]=useState(!defer || typeof IntersectionObserver==="undefined")
  useEffect(()=>{
    const el=preview.current
    if(ready || !el)return
    const observer=new IntersectionObserver(entries=>{
      if(entries.some(entry=>entry.isIntersecting)){
        observer.disconnect()
        setReady(true)
      }
    },{root:el.closest(".sn-journal-messages-wrap"),rootMargin:"600px 0px"})
    observer.observe(el)
    return ()=>observer.disconnect()
  },[ready])
  if(ready)return <SafeMarkdownContent content={text}/>
  return <div data-history-preview="" ref={preview} className="sn-journal-message-markdown"
    style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{text}</div>
}
