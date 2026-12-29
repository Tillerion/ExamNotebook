import { HotPreview } from "../HotPreview"
import { HeaderFold } from "../HeaderFold"
import {ReaderPrimary,ReaderSlot} from "../ReaderBar"
import { Choice } from "./../Choice"
import { WorkspaceImage } from "../../cloud/Media"
import { storage as scopedStorage } from "../../cloud/client"
import { useDeferredValue, useEffect, useRef, useState } from "react"
import { ChatImagePreview } from "../journal/ChatImagePreview"
import { Check, Copy, RefreshCw, Save, Trash2, XCircle } from "lucide-react"
import { Badge } from "../../components/ui/badge"
import { Button } from "../../components/ui/button"
import { StudyQuestionTutor } from "./StudyQuestionTutor"
import type { ForgeTutorAttachment } from "./forgeApi"
import { SafeMarkdownContent } from "../markdown"
import { stripExamEmphasisAsterisks, stripInlineCitationNoise } from "./forgeTextFormat"
import {
  resolveSourceIdFromCitation,
  SourceChip, StudySourceLink,
  useForgeShowSources,
  useNotebookSourcesForCitations,
} from "./SourceChip"
import { useForgeContentZoom } from "./useForgeContentZoom"
import { useTouchWorkspace } from "../ReaderBar"
import { MistakeDetailsEditor } from "./MistakeDetailsEditor"
import { hasMistakeFilters, MistakeFilterBar } from "./MistakeFilterBar"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { ForgeHandoffBanner, type ForgeLaunchIntent } from "./forgeLaunchIntent"
import { ForgeFolderCard } from "./ForgeFolderCard"
import { ForgeFolderDialog, type FolderAction } from "./ForgeFolderDialog"
import {
  browseMistakes,
  createQuizSession,
  extractConflictMistake,
  fetchExamPaper,
  listForgeFolders,
  moveMistakesToFolder,
  removeMistake,
  restoreMistake,
  updateMistake,
  type MistakeEditableFields,
  type MistakeFilters,
  type MistakeItem,
  type MistakePage,
  type ForgeFolders,
} from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"
import { PassageSelectionBar } from "../selection"
import "./forge.css"

const MISTAKE_PAGE_SIZE = 24
const DISPLAY_FIELDS = [["answer", "显示答案"], ["explanation", "显示解析"], ["editor", "显示错因与标签编辑区"]] as const
const FULL_DISPLAY = { answer: true, explanation: true, editor: true }
const COMPACT_DISPLAY = { answer: false, explanation: false, editor: false }
const lastViewByCourse = new Map<string, { filters: MistakeFilters; offset: number; folderMode: boolean; folderId?: string }>()
type MistakeDraft = MistakeEditableFields & { base: MistakeEditableFields; base_updated_at?: string }
type TopicConflict = { attempted: string; latest: MistakeItem }
const mistakeDraftCache = new Map<string, Record<string, MistakeDraft>>()
const draftKey = (notebookId: string) => `sn:mistake-drafts:${notebookId}`
const editableFields = (item: MistakeItem): MistakeEditableFields => ({
  user_note: item.user_note, tags: item.tags, reasons: item.reasons ?? [],
})
const sameFields = (a: MistakeEditableFields, b: MistakeEditableFields) =>
  a.user_note === b.user_note && JSON.stringify(a.tags) === JSON.stringify(b.tags) &&
  JSON.stringify(a.reasons) === JSON.stringify(b.reasons)

function formatMistakeAnswer(answer: MistakeItem["answer"]) {
  if (typeof answer === "boolean") return answer ? "正确" : "错误"
  if (Array.isArray(answer)) return answer.join("、")
  return String(answer ?? "")
}

function MistakeMetadata({ fields }: { fields: MistakeEditableFields }) {
  const items = [
    ...fields.reasons.map((label) => ({ label, tag: false })),
    ...fields.tags.map((label) => ({ label, tag: true })),
  ]
  function chip({ label, tag }: (typeof items)[number]) {
    return <span key={`${tag}:${label}`} className="sn-mistake-meta-chip" title={label}>{tag && "#"}{label}</span>
  }
  return <div className="sn-mistake-meta-chips" aria-label="已保存错因与标签">
    {items.slice(0, 2).map(chip)}
    {items.length > 2 && <details className="sn-mistake-display">
      <summary aria-label={`显示其余 ${items.length - 2} 项错因与标签`}>+{items.length - 2}</summary>
      <div>{items.slice(2).map(chip)}</div>
    </details>}
  </div>
}

function readDrafts(notebookId: string): Record<string, MistakeDraft> {
  try {
    const parsed = JSON.parse(scopedStorage("localStorage").getItem(draftKey(notebookId)) ?? "{}")
    return Object.fromEntries(Object.entries(parsed ?? {}).filter(([, value]) => {
      const draft = value as MistakeDraft | null
      return draft?.base && typeof draft.user_note === "string" && Array.isArray(draft.tags) && Array.isArray(draft.reasons)
    })) as Record<string, MistakeDraft>
  } catch {
    return {}
  }
}

export interface MistakeBookViewProps {
  notebookId: string
  notebookTitle: string
  refreshNonce?: number
  onForgeDataChanged?: () => void
  onLaunchMistakeRetry?: (id: string, title?: string) => void
  onOpenSource?: (sourceId: string, page?: number) => void
  onAskTutor?: (prompt: string, selection?: ForgeTutorAttachment) => void
  onOpenExam?: (assetId: string, title?: string) => void
  launchIntent?: ForgeLaunchIntent | null
  onClearLaunchIntent?: () => void
  onBackToPath?: () => void
}

export function MistakeBookView({
  notebookId,
  notebookTitle,
  refreshNonce,
  onForgeDataChanged,
  onLaunchMistakeRetry,
  onOpenSource,
  onAskTutor,
  onOpenExam,
  launchIntent = null,
  onClearLaunchIntent,
  onBackToPath,
}: MistakeBookViewProps) {
  const [showSources] = useForgeShowSources()
  const viewRef = useRef<HTMLDivElement>(null)
  const notebookSources = useNotebookSourcesForCitations(notebookId)
  const { contentZoomStyle } = useForgeContentZoom()
  const lastView = lastViewByCourse.get(notebookId)
  const [page, setPage] = useState<MistakePage | null>(null)
  const listBodyRef = useRef<HTMLDivElement>(null)
  const [filters, setFilters] = useState<MistakeFilters>(() => lastView?.filters ?? {})
  const deferredFilters = useDeferredValue(filters)
  const [offset, setOffset] = useState(() => lastView?.offset ?? 0)
  const [reload, setReload] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [drafts, setDrafts] = useState(() => mistakeDraftCache.get(notebookId) ?? {})
  const [recoverable, setRecoverable] = useState(() => readDrafts(notebookId))
  const [topicConflicts, setTopicConflicts] = useState<Record<string, TopicConflict>>({})
  const [copiedConflictId, setCopiedConflictId] = useState<string | null>(null)
  const [savingId, setSavingId] = useState<string | null>(null)
  const [retrying, setRetrying] = useState(false)
  const [lastRemoved, setLastRemoved] = useState<Pick<MistakeItem, "id" | "updated_at"> | null>(null)
  const [changingMembership, setChangingMembership] = useState(false)
  const [folders, setFolders] = useState<ForgeFolders>()
  const [folderMode, setFolderMode] = useState(() => lastView?.folderMode ?? false)
  const [folderId, setFolderId] = useState<string | undefined>(() => lastView?.folderId)
  const [folderAction, setFolderAction] = useState<FolderAction>()
  const [selecting, setSelecting] = useState(false)
  const [browseDisplay, setBrowseDisplay] = useState(FULL_DISPLAY)
  const [zoomImage, setZoomImage] = useState<{ url: string; filename: string } | null>(null)
  const [batchDisplay, setBatchDisplay] = useState(COMPACT_DISPLAY)
  const touchWorkspace = useTouchWorkspace()
  const EditorGroup = touchWorkspace ? "details" : "div"
  const display = selecting ? batchDisplay : browseDisplay
  const [pickedIds, setPickedIds] = useState<string[]>([])
  const [movingIds, setMovingIds] = useState<string[]>([])
  const [moveTarget, setMoveTarget] = useState("")
  const [moving, setMoving] = useState(false)
  const [moveError, setMoveError] = useState("")
  const folderSummary = folderMode && !folderId
  const activeFolder = folders?.folders.find((folder) => folder.id === folderId)

  const lastConsumedIntentNonce = useRef<number>(0)
  useEffect(() => {
    if (!launchIntent || launchIntent.target !== "mistakes") return
    if (lastConsumedIntentNonce.current === launchIntent.nonce) return
    lastConsumedIntentNonce.current = launchIntent.nonce
    setFolderMode(false)
    setFolderId(undefined)
    setFilters({ search: launchIntent.topic })
    setOffset(0)
    setPickedIds([])
  }, [launchIntent])

  useEffect(() => {
    lastViewByCourse.set(notebookId, { filters, offset, folderMode, folderId })
  }, [notebookId, filters, offset, folderMode, folderId])

  function setDraft(id: string, draft?: MistakeDraft) {
    const next = { ...mistakeDraftCache.get(notebookId) }
    if (draft) next[id] = draft
    else delete next[id]
    mistakeDraftCache.set(notebookId, next)
    setDrafts(next)
    const stored = readDrafts(notebookId)
    if (draft) stored[id] = draft
    else delete stored[id]
    try {
      scopedStorage("localStorage").setItem(draftKey(notebookId), JSON.stringify(stored))
    } catch {
      // The active session still keeps the draft when storage is unavailable.
    }
    setRecoverable(stored)
  }

  useEffect(() => {
    if (folderSummary) {
      setLoading(false)
      return
    }
    const controller = new AbortController()
    setLoading(true)
    void browseMistakes(notebookId, { ...deferredFilters, folder_id: folderMode ? folderId : undefined, limit: MISTAKE_PAGE_SIZE, offset }, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return
        if (offset > 0 && offset >= result.total) {
          setOffset(Math.floor(Math.max(0, result.total - 1) / MISTAKE_PAGE_SIZE) * MISTAKE_PAGE_SIZE)
          return
        }
        setPage(result)
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) {
          setPage(null)
          setError(err instanceof Error ? err.message : "加载错题本失败")
        }
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [notebookId, deferredFilters, offset, reload, refreshNonce, folderMode, folderId, folderSummary])

  useEffect(() => {
    if (!folderMode && !movingIds.length) return
    const controller = new AbortController()
    void listForgeFolders(notebookId, "mistakes", controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return
        setFolders(result)
        if (folderId && folderId !== "unfiled" && !result.folders.some((folder) => folder.id === folderId)) {
          setFolderId(undefined)
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "无法读取文件夹")
      })
    return () => controller.abort()
  }, [notebookId, folderMode, movingIds.length, folderId, reload, refreshNonce])

  const applyLatestMistake = (latest: MistakeItem) => {
    setPage((current) =>
      current
        ? { ...current, items: current.items.map((item) => (item.id === latest.id ? latest : item)) }
        : current,
    )
  }

  const copyConflictText = async (key: string, text: string) => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text)
      }
      setCopiedConflictId(key)
      window.setTimeout(() => {
        setCopiedConflictId((cur) => (cur === key ? null : cur))
      }, 2200)
    } catch {
      setError("复制失败，请直接选中文本框内的内容手动复制。")
    }
  }

  const handleSaveNote = async (mistake: MistakeItem, draft: MistakeDraft) => {
    if (savingId) return
    if (((mistake.user_note && !draft.user_note.trim()) || (mistake.tags.length && !draft.tags.length)
      || (mistake.reasons?.length && !draft.reasons.length))
      && !window.confirm("确认保存并清空已保存的错因、提醒或标签？")) return
    setSavingId(mistake.id)
    setError(null)
    try {
      const updated = await updateMistake(notebookId, mistake.id, {
        user_note: draft.user_note,
        tags: draft.tags,
        reasons: draft.reasons,
        expected: draft.base,
        base_updated_at: draft.base_updated_at ?? mistake.updated_at,
      })
      applyLatestMistake(updated)
      setDraft(mistake.id)
      setTopicConflicts((prev) => {
        if (!(mistake.id in prev)) return prev
        const next = { ...prev }
        delete next[mistake.id]
        return next
      })
      setReload((value) => value + 1)
    } catch (err) {
      const latest = extractConflictMistake(err)
      if (latest) {
        applyLatestMistake(latest)
      } else {
        setReload((value) => value + 1)
      }
      setError(err instanceof Error ? err.message : "保存备注失败")
    } finally {
      setSavingId(null)
    }
  }

  const filtered = hasMistakeFilters(filters)
  const retrySelection = filtered || Boolean(folderMode && folderId)
  const waiting = loading || deferredFilters !== filters
  const retryIds = page?.retry_ids ?? []

  const handleManualRemove = async (mistakeId: string) => {
    if (changingMembership) return
    setChangingMembership(true)
    setError(null)
    try {
      const removed = await removeMistake(notebookId, mistakeId)
      setLastRemoved({ id: removed.id, updated_at: removed.updated_at })
      setDraft(mistakeId)
      setReload((value) => value + 1)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "移出错题本失败")
    } finally {
      setChangingMembership(false)
    }
  }

  async function handleUndoRemove() {
    if (!lastRemoved || changingMembership) return
    setChangingMembership(true)
    setError(null)
    try {
      await restoreMistake(notebookId, lastRemoved.id, lastRemoved.updated_at)
      setLastRemoved(null)
      setReload((value) => value + 1)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "撤回移出失败")
    } finally {
      setChangingMembership(false)
    }
  }

  async function openOriginExam(origin: NonNullable<MistakeItem["exam_origin"]>) {
    setError(null)
    try {
      const exam = await fetchExamPaper(notebookId, origin.asset_id)
      if (exam.revision !== origin.revision) {
        setError(`原卷已更新至第 ${exam.revision} 版，本题卡保留的是第 ${origin.revision} 版。`)
        return
      }
      onOpenExam?.(exam.id, exam.title)
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法打开来源试卷")
    }
  }

  async function saveTopic(mistake: MistakeItem, nextTopic: string) {
    setError(null)
    try {
      const updated = await updateMistake(notebookId, mistake.id, {
        knowledge_point: nextTopic,
        base_updated_at: mistake.updated_at,
        expected_knowledge_point: mistake.knowledge_point,
      })
      applyLatestMistake(updated)
      setTopicConflicts((prev) => {
        if (!(mistake.id in prev)) return prev
        const next = { ...prev }
        delete next[mistake.id]
        return next
      })
      setReload((value) => value + 1)
    } catch (err) {
      const latest = extractConflictMistake(err)
      if (latest) {
        applyLatestMistake(latest)
        setTopicConflicts((prev) => ({ ...prev, [mistake.id]: { attempted: nextTopic, latest } }))
      } else {
        setReload((value) => value + 1)
      }
      setError(err instanceof Error ? err.message : "无法更新知识板块")
    }
  }

  async function updateTopic(mistake: MistakeItem) {
    const topic = window.prompt("知识板块（最多 40 字）", mistake.knowledge_point)
    if (topic === null) return
    await saveTopic(mistake, topic.trim())
  }

  async function toggleAnswerDispute(mistake: MistakeItem) {
    const nextDisputed = !mistake.answer_disputed
    let reason = mistake.dispute_reason || ""
    if (nextDisputed) {
      const input = window.prompt("请简述答案争议依据（可选，标记后将暂停重练与薄弱点统计）：", reason)
      if (input === null) return
      reason = input.trim()
    }
    setError(null)
    try {
      await updateMistake(notebookId, mistake.id, {
        answer_disputed: nextDisputed,
        dispute_reason: nextDisputed ? reason : "",
      })
      setReload((value) => value + 1)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新答案争议状态失败")
    }
  }

  async function correctMistakeAnswer(mistake: MistakeItem) {
    const currentText = formatMistakeAnswer(mistake.answer)
    const hint =
      mistake.question_type === "single_choice"
        ? "输入正确选项字母（如 B），留空则恢复原题钥："
        : mistake.question_type === "multiple_choice"
          ? "输入正确选项字母并用逗号分隔（如 A,C），留空则恢复原题钥："
          : mistake.question_type === "true_false"
            ? "输入 正确 或 错误，留空则恢复原题钥："
            : "输入更正后的参考答案，留空则恢复原题钥："
    const raw = window.prompt(hint, currentText)
    if (raw === null) return
    const trimmed = raw.trim()
    let corrected: unknown = null
    if (trimmed) {
      if (mistake.question_type === "multiple_choice") {
        corrected = trimmed.split(/[\s,，、/]+/).filter(Boolean)
      } else {
        corrected = trimmed
      }
    }
    setError(null)
    try {
      await updateMistake(notebookId, mistake.id, {
        corrected_answer: corrected,
        ...(trimmed ? { answer_disputed: false } : {}),
      })
      setReload((value) => value + 1)
      onForgeDataChanged?.()
    } catch (err) {
      setError(err instanceof Error ? err.message : "更正答案失败")
    }
  }

  const handleStartRetry = async (mistakeIds?: string[]) => {
    setRetrying(true)
    setError(null)
    try {
      const quiz = await createQuizSession(notebookId, { mode: "mistake_retry", mistake_ids: mistakeIds })
      onForgeDataChanged?.()
      onLaunchMistakeRetry?.(quiz.id, quiz.title)
    } catch (err) {
      setError(err instanceof Error ? err.message : "启动错题重刷失败")
    } finally {
      setRetrying(false)
    }
  }

  function openFolder(id?: string) {
    setFolderId(id)
    setOffset(0)
    setError(null)
    setSelecting(false)
    setPickedIds([])
  }

  function startMove(ids: string[], current?: string | null) {
    setMoveTarget(current ?? "")
    setMoveError("")
    setMovingIds(ids)
  }

  async function moveQuestions() {
    if (moving) return
    setMoving(true)
    setMoveError("")
    try {
      await moveMistakesToFolder(notebookId, movingIds, moveTarget || null)
      setMovingIds([])
      setPickedIds([])
      setSelecting(false)
      setReload((value) => value + 1)
    } catch (err) {
      setMoveError(err instanceof Error ? err.message : "无法移动题目")
    } finally {
      setMoving(false)
    }
  }

  return (
    <div ref={viewRef} className="sn-forge-view" data-testid="forge-mistakes-view">
      <header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon sn-forge-tone-mistakes">
            <XCircle size={16} />
          </span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>
            错题本
          </h2>
        </div>
        <div className="sn-forge-header-actions">
          <HeaderFold surface="mistakes" />
          {lastRemoved && <div className="sn-mistake-undo">
            <span role="status">已移出错题本</span>
            <Button type="button" size="sm" variant="outline" disabled={changingMembership}
              onClick={() => void handleUndoRemove()}>撤回</Button>
          </div>}
          {!folderSummary && <ReaderPrimary><Button
            type="button"
            size="sm"
            variant="default"
            disabled={waiting || retrying || !(retrySelection ? retryIds.length : page?.default_retryable)}
            onClick={() => void handleStartRetry(retrySelection ? retryIds : undefined)}
            data-testid="mistakes-start-retry-btn"
          >
            <RefreshCw size={13} />
            <span>{retrying ? "正在组卷…" : retrySelection ? `重练${filtered ? "筛选后" : "文件夹内"}的 ${retryIds.length} 道` : "一键重刷错题"}</span>
          </Button></ReaderPrimary>}
        </div>
        <ReaderSlot group="read"><div className="sn-collection-nav sn-collection-controls" data-organizing={selecting || undefined}>
        <div className="sn-forge-seg" role="group" aria-label="错题本浏览方式">
          <button type="button" aria-pressed={!folderMode} className={!folderMode ? "is-active" : ""}
            onClick={() => { setFolderMode(false); openFolder() }}>全部题目</button>
          <button type="button" aria-pressed={folderMode} className={folderMode ? "is-active" : ""}
            onClick={() => { setFolderMode(true); openFolder() }}>文件夹</button>
        </div>
        {folderSummary ? <Button size="sm" variant="outline" onClick={() => setFolderAction({ type: "create" })}>新建文件夹</Button>
          : <Button size="sm" variant="outline" aria-pressed={selecting} onClick={() => {
            setSelecting(!selecting)
            setPickedIds([])
            if (!selecting) setBatchDisplay(COMPACT_DISPLAY)
          }}>{selecting ? "完成整理" : "批量整理"}</Button>}
        {selecting && !folderSummary && <Button size="sm" disabled={!pickedIds.length || waiting}
          onClick={() => startMove(pickedIds, folderId === "unfiled" ? null : folderId)}>移动 {pickedIds.length} 道</Button>}
        {!folderSummary && <details className="sn-mistake-display">
          <summary>显示内容</summary>
          <div>
            {DISPLAY_FIELDS.map(([key, label]) => <label key={key}>
              <input type="checkbox" checked={display[key]} onChange={(event) => {
                const next = { ...display, [key]: event.target.checked }
                if (selecting) setBatchDisplay(next)
                else setBrowseDisplay(next)
              }} /> {label}
            </label>)}
          </div>
        </details>}
        </div></ReaderSlot>
      </header>
      {folderMode && folderId && (
        <ReaderSlot group="read"><nav className="sn-collection-nav sn-collection-controls" aria-label="错题本文件夹位置">
          <Button size="sm" variant="ghost" onClick={() => openFolder()}>返回文件夹</Button>
          <strong>{folderId === "unfiled" ? "未分类" : activeFolder?.name}</strong>
          {activeFolder && <>
            <Button size="sm" variant="ghost" aria-label="重命名文件夹"
              onClick={() => setFolderAction({ type: "rename", folder: activeFolder })}>重命名</Button>
            <Button size="sm" variant="ghost" aria-label="删除文件夹"
              onClick={() => setFolderAction({ type: "delete", folder: activeFolder })}>删除</Button>
          </>}
        </nav></ReaderSlot>
      )}
      {launchIntent?.target === "mistakes" && (
        <div className="sn-forge-handoff-wrap">
          <ForgeHandoffBanner
            intent={launchIntent}
            target="mistakes"
            description="已自动按该考点过滤错题列表"
            onBackToPath={onBackToPath}
            onClear={() => {
              setFilters({})
              setOffset(0)
              onClearLaunchIntent?.()
            }}
          />
        </div>
      )}
      {!folderSummary && <ReaderSlot group="read"><MistakeFilterBar value={filters} facets={page?.facets ?? {}} total={waiting ? undefined : page?.total}
        onChange={(next) => { setError(null); setFilters(next); setOffset(0); setPickedIds([]) }} /></ReaderSlot>}

      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            onDismiss={() => setError(null)}
          />
        )}
      </ForgeNoticeStack>

      {folderSummary ? (
        <div className="sn-forge-body">
          {folders ? <div className="sn-collection-folders">
            <ForgeFolderCard name="未分类" count={folders.unfiled} unit="题" onOpen={() => openFolder("unfiled")} />
            {folders.folders.map((folder) => <ForgeFolderCard key={folder.id} name={folder.name} count={folder.count} unit="题" onOpen={() => openFolder(folder.id)} />)}
          </div> : <p role="status">正在读取文件夹…</p>}
        </div>
      ) : waiting ? (
        <HotPreview course={notebookId} resource="forge/mistakes/browse"><div className="sn-forge-empty">正在加载本课错题…</div></HotPreview>
      ) : !page && error ? null : !page?.items.length ? (
        <div className="sn-forge-empty">
          <div>{filtered ? "没有符合当前筛选条件的题目。" : folderMode ? "这个文件夹还没有题目。" : "本课还没有收录题目。"}</div>
          {!filtered && !folderMode && <div style={{ fontSize: "var(--sn-type-meta, 12px)" }}>
            即时刷题答错会自动收入，答对后也可以主动收录好题。
          </div>}
        </div>
      ) : (
        <div className="sn-forge-body" ref={listBodyRef}>
          <div key={offset} className="sn-forge-zoom-content sn-mistake-page-list" style={contentZoomStyle}>
          {page.items.map((m) => {
            const original = editableFields(m)
            const draft = drafts[m.id]
            const dirty = Boolean(draft && !sameFields(draft, original))
            const stampChanged = Boolean(draft?.base_updated_at && draft.base_updated_at !== m.updated_at)
            const conflict = Boolean(dirty && draft && (!sameFields(draft.base, original) || stampChanged))
            const topicConflict = topicConflicts[m.id]
            const stored = recoverable[m.id]
            return (
            <article
              key={m.id}
              className="sn-forge-quiz-card"
              data-testid={`mistake-card-${m.id}`}
            >
              <header className="sn-mistake-card-header">
                <div className="sn-mistake-card-meta">
                  {selecting && <input type="checkbox" aria-label={`选择题目 ${m.stem.slice(0, 56)}`}
                    checked={pickedIds.includes(m.id)} onChange={(event) => setPickedIds((ids) => event.target.checked
                      ? [...ids, m.id] : ids.filter((id) => id !== m.id))} />}
                  {!selecting && <>
                  {m.question_type === "review_only" && <Badge variant="secondary" className="sn-quiz-status-badge">仅复习</Badge>}
                  <span className="sn-mistake-score"
                    aria-label={`重做答对 ${m.retry_correct_count} 次，累计答错 ${m.wrong_count} 次`}
                    title={`重做答对 ${m.retry_correct_count} 次，累计答错 ${m.wrong_count} 次`}>
                    <span><Check size={13} />{m.retry_correct_count}</span>
                    <span><XCircle size={13} />{m.wrong_count}</span>
                  </span>
                  {m.saved_as_good ? <Badge variant="accent">好题</Badge> : null}
                  {m.answer_disputed ? (
                    <Badge variant="secondary" className="sn-quiz-status-badge" title={m.dispute_reason || "已标记答案存疑，暂停重练与薄弱点统计"}>
                      答案存疑 · 已暂停重练
                    </Badge>
                  ) : null}
                  {m.corrected_answer != null ? (
                    <Badge variant="accent" className="sn-quiz-status-badge" title={`原题钥：${formatMistakeAnswer(m.original_answer)}`}>
                      已更正答案（原：{formatMistakeAnswer(m.original_answer)}）
                    </Badge>
                  ) : null}
                  <Button size="sm" variant="ghost" className="sn-quiz-status-badge"
                    aria-label={`编辑知识板块 ${m.knowledge_point || "未标注"}`} onClick={() => void updateTopic(m)}>
                    {m.knowledge_point || "未标注"}
                  </Button>
                  {m.exam_origin && <Button type="button" size="sm" variant="outline" onClick={() => void openOriginExam(m.exam_origin!)}>
                    {m.exam_origin.title} · 第 {m.exam_origin.number} 题 · v{m.exam_origin.revision}
                  </Button>}
                  </>}
                  {(original.reasons.length > 0 || original.tags.length > 0) &&
                    <MistakeMetadata fields={original} />}
                </div>
                {!selecting && <div className="sn-mistake-card-actions">
                  <StudySourceLink citation={m.source_citation} sources={notebookSources} onOpenSource={onOpenSource} />
                  {m.question_type !== "review_only" && <Button type="button" size="sm" variant="outline"
                    disabled={retrying || Boolean(m.answer_disputed)}
                    title={m.answer_disputed ? "答案存疑已暂停重练，请先更正答案" : undefined}
                    onClick={() => void handleStartRetry([m.id])}>
                    <RefreshCw size={13} /> 再练此题
                  </Button>}
                  {onAskTutor && <StudyQuestionTutor
                    selection={{ kind: "mistake", item_id: m.id }} stem={stripInlineCitationNoise(m.stem)}
                    options={m.question_type === "true_false" ? ["正确", "错误"] : m.options.map(stripInlineCitationNoise)}
                    answer={m.exam_origin?.answer_markdown || formatMistakeAnswer(m.answer)}
                    explanation={m.explanation} testId={`mistake-ask-ai-${m.id}`} onAsk={onAskTutor} />}
                  <details className="sn-mistake-display">
                    <summary>更多</summary>
                    <div>
                    <Button size="sm" variant="ghost" onClick={(event) => {
                      event.currentTarget.closest("details")?.removeAttribute("open")
                      void toggleAnswerDispute(m)
                    }}>{m.answer_disputed ? "取消答案存疑" : "标记答案有误"}</Button>
                    <Button size="sm" variant="ghost" onClick={(event) => {
                      event.currentTarget.closest("details")?.removeAttribute("open")
                      void correctMistakeAnswer(m)
                    }}>{m.corrected_answer != null ? "修改更正答案" : "更正参考答案"}</Button>
                    <Button size="sm" variant="ghost" onClick={(event) => {
                      event.currentTarget.closest("details")?.removeAttribute("open")
                      startMove([m.id], m.folder_id)
                    }}>移到文件夹</Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={changingMembership}
                    onClick={() => void handleManualRemove(m.id)}
                    data-testid={`mistake-remove-${m.id}`}
                  >
                    <Check size={13} />
                    <span>手动移出错题本</span>
                  </Button>
                    </div>
                  </details>
                </div>}
              </header>

              <div className="sn-study-text"><SafeMarkdownContent content={stripInlineCitationNoise(m.stem)} /></div>

              {m.images && m.images.length > 0 && (
                <div className="sn-mistake-images" data-testid={`mistake-images-${m.id}`}>
                  {m.images.map((img) => (
                    <button
                      key={img.id}
                      type="button"
                      className="sn-mistake-image-thumb-btn"
                      title={`点击放大查看原题配图：${img.filename}`}
                      onClick={() => setZoomImage({ url: img.url, filename: img.filename })}
                    >
                      <WorkspaceImage src={img.url} alt={img.filename} className="sn-mistake-image-thumb" />
                    </button>
                  ))}
                </div>
              )}

              {(m.question_type === "true_false" || m.options.length > 0) && (
                <ul className="sn-mistake-options-list">
                  {(m.question_type === "true_false" ? ["正确", "错误"] : m.options).map((o, i) => {
                    const correct = display.answer && m.correct_option_indices?.includes(i)
                    const count = display.answer ? m.wrong_option_counts?.[String(i)] ?? 0 : 0
                    return (
                      <li key={i} className={`sn-mistake-option${correct ? " is-correct" : count > 0 ? " is-wrong" : ""}`}>
                        <div className="sn-forge-inline-md sn-study-text">
                          <SafeMarkdownContent content={stripInlineCitationNoise(o)} />
                        </div>
                        {correct ? <span className="sn-quiz-option-feedback"><Check size={13} /> 正确答案</span> : count > 0 && (
                          <span className="sn-quiz-option-feedback">
                            <XCircle size={13} /> <span>曾选错</span>
                            {count > 1 && <span className="sn-mistake-option-count" aria-label={`误选 ${count} 次`}>{count}</span>}
                          </span>
                        )}
                      </li>
                    )
                  })}
                </ul>
              )}

              {(display.answer || display.explanation || (!selecting && showSources && m.source_citation)) &&
              <div className="sn-forge-explanation">
                <div className="sn-quiz-answer-grid">
                  {display.answer && <>
                  <span className="sn-quiz-tag">[答案]</span>
                  <div className="sn-quiz-answer-val sn-study-text">
                    <SafeMarkdownContent
                      content={
                        m.exam_origin?.answer_markdown || formatMistakeAnswer(m.answer) || "原卷未提供可匹配的答案"
                      }
                    />
                  </div>
                  </>}
                  {display.explanation && m.explanation && (
                    <>
                      <span className="sn-quiz-tag">[解析]</span>
                      <div className="sn-quiz-explain-body sn-study-text">
                        <SafeMarkdownContent
                          content={stripExamEmphasisAsterisks(
                            stripInlineCitationNoise(m.explanation),
                          )}
                        />
                      </div>
                    </>
                  )}
                </div>
                {!selecting && showSources && m.source_citation && (() => {
                  const matchedSourceId = resolveSourceIdFromCitation(m.source_citation, notebookSources)
                  const fallbackExamClick =
                    !matchedSourceId && m.exam_origin && onOpenExam
                      ? () => onOpenExam(m.exam_origin!.asset_id, m.exam_origin!.title)
                      : undefined
                  return (
                    <div className="sn-quiz-source-row">
                      <SourceChip
                        label={m.source_citation}
                        sourceId={matchedSourceId}
                        onOpenSource={onOpenSource}
                        onClick={fallbackExamClick}
                      />
                    </div>
                  )
                })()}
              </div>}

              {topicConflict && (
                <div className="sn-mistake-conflict" role="alert" data-testid={`mistake-topic-conflict-${m.id}`}>
                  <strong>知识板块已在其他窗口更新，未覆盖最新内容</strong>
                  <span>服务端最新板块：{topicConflict.latest.knowledge_point || "未标注"}</span>
                  <span>你刚尝试保存的板块：{topicConflict.attempted || "（清空）"}</span>
                  <div className="sn-mistake-conflict-actions">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => void copyConflictText(`topic:${m.id}`, topicConflict.attempted)}
                    >
                      <Copy size={12} /> {copiedConflictId === `topic:${m.id}` ? "已复制" : "复制我的修改"}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setTopicConflicts((prev) => {
                          const next = { ...prev }
                          delete next[m.id]
                          return next
                        })
                      }}
                    >
                      采用最新板块
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="secondary"
                      onClick={() => void saveTopic(m, topicConflict.attempted)}
                    >
                      仍改为「{topicConflict.attempted || "未标注"}」
                    </Button>
                  </div>
                </div>
              )}

              {display.editor && <EditorGroup className="mistake-details">
              {touchWorkspace && <summary>错因、标签与备注{conflict ? " · 内容有更新" : dirty ? " · 未保存" : stored && !sameFields(stored,original) ? " · 可恢复草稿" : ""}</summary>}
              <MistakeDetailsEditor notebookId={notebookId} value={draft ?? original} showReasons={m.wrong_count > 0 || !m.saved_as_good}
                disabled={savingId === m.id} onChange={(next) => setDraft(m.id, sameFields(next, original)
                  ? undefined : { ...next, base: draft?.base ?? original, base_updated_at: draft?.base_updated_at ?? m.updated_at })} />
              <div className="sn-mistake-draft-fields">
                {!draft && stored && !sameFields(stored, original) && (
                  <Button type="button" size="sm" variant="outline" onClick={() => setDraft(m.id, stored)}>恢复未保存改动</Button>
                )}
                {conflict && draft && <div className="sn-mistake-conflict" role="alert" data-testid={`mistake-conflict-${m.id}`}>
                  <strong>其他窗口保存了新内容，已保留你的未保存草稿</strong>
                  <span>服务端最新 · 板块：{m.knowledge_point || "未标注"} · 错因：{original.reasons.join("、") || "–"} · 标签：{original.tags.join("、") || "–"}</span>
                  <span>服务端最新提醒：{original.user_note || "–"}</span>
                  <span>你的未保存草稿 · 错因：{draft.reasons.join("、") || "–"} · 标签：{draft.tags.join("、") || "–"} · 提醒：{draft.user_note || "–"}</span>
                  <div className="sn-mistake-conflict-actions">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        const text = [
                          draft.reasons.length ? `错因：${draft.reasons.join("、")}` : "",
                          draft.tags.length ? `标签：${draft.tags.join("、")}` : "",
                          draft.user_note ? `提醒：${draft.user_note}` : "",
                        ].filter(Boolean).join("\n")
                        void copyConflictText(`draft:${m.id}`, text)
                      }}
                    >
                      <Copy size={12} /> {copiedConflictId === `draft:${m.id}` ? "已复制草稿" : "复制我的草稿"}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => setDraft(m.id)}
                    >
                      采用最新内容
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => setReload((value) => value + 1)}
                    >
                      刷新最新内容
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={() => setDraft(m.id, { ...draft, base: original, base_updated_at: m.updated_at })}
                    >
                      保留当前草稿
                    </Button>
                  </div>
                </div>}
                {dirty && <div className="sn-mistake-draft-status">
                  <span role="status">未保存</span>
                  <Button type="button" size="sm" variant="ghost" disabled={savingId === m.id} onClick={() => setDraft(m.id)}>
                    撤销改动
                  </Button>
                </div>}
                <Button
                  type="button"
                  size="sm"
                  variant="secondary"
                  disabled={!dirty || !!savingId || !!conflict}
                  onClick={() => { if (draft) void handleSaveNote(m, draft) }}
                >
                  <Save size={13} />
                  <span>保存</span>
                </Button>
              </div>
              </EditorGroup>}
            </article>
          )})}
          {page.total > MISTAKE_PAGE_SIZE && <nav className="sn-collection-controls" aria-label="题目分页">
            <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => {
              setOffset(offset - MISTAKE_PAGE_SIZE)
              listBodyRef.current?.scrollTo({ top: 0, behavior: "auto" })
            }}>上一页</Button>
            <span className="sn-collection-count">{1 + Math.floor(offset / MISTAKE_PAGE_SIZE)} / {Math.ceil(page.total / MISTAKE_PAGE_SIZE)}</span>
            <Button size="sm" variant="outline" disabled={offset + MISTAKE_PAGE_SIZE >= page.total} onClick={() => {
              setOffset(offset + MISTAKE_PAGE_SIZE)
              listBodyRef.current?.scrollTo({ top: 0, behavior: "auto" })
            }}>下一页</Button>
          </nav>}
          </div>
        </div>
      )}
      {folderAction && <ForgeFolderDialog notebookId={notebookId} scope="mistakes" action={folderAction}
        onClose={() => setFolderAction(undefined)} onChanged={() => {
          if (folderAction.type === "delete") openFolder()
          setFolderAction(undefined)
          setReload((value) => value + 1)
        }} />}
      {!!movingIds.length && <ForgeActionDialog title="移动题目" onClose={() => { if (!moving) setMovingIds([]) }}>
        <label className="sn-forge-action-choice">
          <span>将 {movingIds.length} 道题移到</span>
          <Choice value={moveTarget} disabled={moving || !folders} onChange={(event) => setMoveTarget(event.target.value)}>
            <option value="">未分类</option>
            {folders?.folders.map((folder) => <option key={folder.id} value={folder.id}>{folder.name}</option>)}
          </Choice>
        </label>
        {moveError && <p role="alert">{moveError}</p>}
        <div className="sn-forge-action-buttons">
          <Button size="sm" variant="outline" disabled={moving} onClick={() => setMovingIds([])}>取消</Button>
          <Button size="sm" disabled={moving || !folders} onClick={() => void moveQuestions()}>{moving ? "正在移动…" : "移动"}</Button>
        </div>
      </ForgeActionDialog>}
      {zoomImage && (
        <ChatImagePreview image={zoomImage} onClose={() => setZoomImage(null)} />
      )}
      <PassageSelectionBar
        containerRef={viewRef}
        notebookId={notebookId}
        contextTitle={`${notebookTitle} · 错题本`}
        onAskTutor={onAskTutor ? (prompt) => onAskTutor(prompt) : undefined}
        onForgeDataChanged={onForgeDataChanged}
        enabled={!folderSummary}
        testId="mistakes-selection-toolbar"
      />
    </div>
  )
}

export { Trash2 }
