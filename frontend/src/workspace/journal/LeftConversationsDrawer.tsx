import {useConversationRead,useConversationRefresh} from "./conversationSync"
import { storage as scopedStorage } from "../../cloud/client"
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react"
import { Search, MoreHorizontal, SquarePen, MessagesSquare } from "lucide-react"
import {
  deleteConversation,
  formatErrorMessage,
  formatTimestamp,
  listConversationMessages,
  listConversations,
  setPrimaryConversation,
  sortByUpdatedDesc,
  updateConversation,
  createConversation,
} from "./api"
import { serializeV3ToMarkdown } from "./rich/RichReplyV3View"
import { extractOfflineLiteralExcerpt, parseHistoryMessageContent } from "./turnStream"
import type { Conversation, HistoryMessage } from "./types"
import { useHasConversationDraft } from "./useConversationDraft"

function DraftBadge({ conversation }: { conversation: Conversation }) {
  const pending = useHasConversationDraft(conversation.notebook_id, conversation.id)
  return pending ? <span className="sn-conv-drawer-badge">草稿</span> : null
}

const DEFAULT_UNTITLED_CONVERSATION = "新会话"
const MAX_TITLE_LENGTH = 120
const META_FALLBACK_STORAGE_KEY = "examnotebook.convMetaOverrides.v1"

interface LocalConvMetaOverride {
  primaryId?: string | null
  pinnedIds?: string[]
}

function loadLocalOverrides(notebookId: string): LocalConvMetaOverride {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return {}
    const raw = scopedStorage("localStorage").getItem(META_FALLBACK_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, LocalConvMetaOverride>
    return parsed?.[notebookId] ?? {}
  } catch {
    return {}
  }
}

function saveLocalOverrides(notebookId: string, next: LocalConvMetaOverride): void {
  try {
    if (typeof window === "undefined" || !scopedStorage("localStorage")) return
    const raw = scopedStorage("localStorage").getItem(META_FALLBACK_STORAGE_KEY)
    const all = raw ? (JSON.parse(raw) as Record<string, LocalConvMetaOverride>) : {}
    all[notebookId] = next
    scopedStorage("localStorage").setItem(META_FALLBACK_STORAGE_KEY, JSON.stringify(all))
  } catch {
    // ignore storage limits
  }
}

function isServerMetaMissing(conv: Conversation): boolean {
  return conv.is_primary === undefined && conv.pinned === undefined
}

function applyEffectiveMeta(
  list: readonly Conversation[],
  notebookId: string,
): Conversation[] {
  if (list.length === 0) return []
  if (!list.every(isServerMetaMissing)) {
    return [...list]
  }
  const ov = loadLocalOverrides(notebookId)
  const pinnedSet = new Set(ov.pinnedIds ?? [])
  return list.map((item) => ({
    ...item,
    is_primary: ov.primaryId ? item.id === ov.primaryId : false,
    pinned: pinnedSet.has(item.id),
  }))
}

function serializeMessageToMarkdown(msg: HistoryMessage): string {
  const roleLabel = msg.role === "user" ? "用户提问" : "AI 助教"
  const parsed = parseHistoryMessageContent(msg.content_json)
  let body = ""
  if (parsed.kind === "v1") {
    body = parsed.text
  } else if (parsed.kind === "v4") {
    body = parsed.answer.raw_text
  } else if (parsed.kind === "v3") {
    body = serializeV3ToMarkdown(parsed.answer)
  } else {
    body = parsed.answer.parts
      .map((part) => {
        const lit =
          parsed.answer.provider === "offline" && part.origin === "course"
            ? extractOfflineLiteralExcerpt(part.markdown)
            : null
        return (lit ?? part.markdown).trim()
      })
      .filter(Boolean)
      .join("\n\n")
  }
  return `### ${roleLabel}\n\n${body.trim()}`
}

function triggerMarkdownDownload(title: string, content: string): void {
  const safeBase =
    title
      .replace(/[\\/:*?"<>|]+/g, "_")
      .trim()
      .slice(0, 64) || "conversation"
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" })
  const url = URL.createObjectURL(blob)
  const a = document.createElement("a")
  a.href = url
  a.download = `${safeBase}.md`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function classifyDateBucket(iso: string, nowMs: number): "today" | "week" | "older" {
  const dt = new Date(iso)
  if (Number.isNaN(dt.getTime())) return "older"
  const now = new Date(nowMs)
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime()
  const t = dt.getTime()
  if (t >= startOfToday) return "today"
  if (t >= startOfToday - 6 * 86_400_000) return "week"
  return "older"
}

export interface LeftConversationsDrawerProps {
  notebookId: string
  refreshVersion?: number
  openConversationIds?: ReadonlySet<string>
  activeConversationId?: string | null
  streamingConversationIds?: ReadonlySet<string>
  onOpenConversation?: (conversation: Conversation) => void
  onOpenRegularConversation?: (conversation: Conversation) => void
  onSplitOpenConversation?: (conversation: Conversation) => void
  onConversationsLoaded?: (conversations: Conversation[]) => void
  onConversationRenamed?: (conversation: Conversation) => void
  onConversationDeleted?: (conversationId: string) => void
  onConversationMetaChanged?: (conversation: Conversation) => void
}

interface RowMenuState {
  conv: Conversation
  left: number
  top: number
  triggerEl: HTMLElement | null
}

export function LeftConversationsDrawer({
  notebookId,
  refreshVersion = 0,
  openConversationIds,
  activeConversationId,
  streamingConversationIds,
  onOpenConversation,
  onOpenRegularConversation,
  onSplitOpenConversation,
  onConversationsLoaded,
  onConversationRenamed,
  onConversationDeleted,
  onConversationMetaChanged,
}: LeftConversationsDrawerProps) {
  const [conversations, setConversations] = useState<Conversation[]>([])
  const [loading, setLoading] = useState<boolean>(Boolean(notebookId))
  const [error, setError] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [searchQuery, setSearchQuery] = useState("")
  const [attempt, setAttempt] = useState(0)

  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState("")
  const [renamingBusy, setRenamingBusy] = useState(false)
  const renameInputRef = useRef<HTMLInputElement>(null)

  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null)
  const [deletingBusy, setDeletingBusy] = useState(false)
  const [actionNotice, setActionNotice] = useState<string | null>(null)

  const [menuState, setMenuState] = useState<RowMenuState | null>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const firstMenuItemRef = useRef<HTMLButtonElement>(null)

  const loadedCallbackRef = useRef(onConversationsLoaded)
  loadedCallbackRef.current = onConversationsLoaded

  const refreshList = useCallback(() => {
    setAttempt((n) => n + 1)
  }, [])

  const sync=useConversationRefresh()
  const [metaWrites,setMetaWrites]=useState(0)
  const loaded=useRef(false)
  useConversationRead(notebookId, String(refreshVersion), sync.generation, attempt,
    sync.listBusy || creating || renamingBusy || deletingBusy || metaWrites>0, (signal,current)=>{
      if(!loaded.current){
        setLoading(true)
        setError(null)
      }
      void listConversations(notebookId,signal,loaded.current || sync.generation>0)
        .then(rows=>{
          if(!current())return
          const scoped=sortByUpdatedDesc(applyEffectiveMeta(
            rows.filter(c=>c.notebook_id===notebookId),notebookId))
          loaded.current=true
          setConversations(scoped)
          setError(null)
          setLoading(false)
          loadedCallbackRef.current?.(scoped)
        })
        .catch(err=>{
          if(!current())return
          setLoading(false)
          if(!loaded.current)setError(formatErrorMessage(err,"加载课程对话列表失败。"))
        })
    })

  useEffect(() => {
    if (!renamingId) return
    const raf = window.requestAnimationFrame(() => {
      renameInputRef.current?.focus()
      renameInputRef.current?.select()
    })
    return () => window.cancelAnimationFrame(raf)
  }, [renamingId])

  useEffect(() => {
    if (!menuState) return
    const raf = window.requestAnimationFrame(() => {
      firstMenuItemRef.current?.focus()
    })
    const onPointerDown = (ev: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(ev.target as Node)) {
        setMenuState(null)
      }
    }
    const onKeyDown = (ev: globalThis.KeyboardEvent) => {
      if (ev.key === "Escape") {
        ev.preventDefault()
        const trigger = menuState.triggerEl
        setMenuState(null)
        window.requestAnimationFrame(() => trigger?.focus())
      }
    }
    document.addEventListener("mousedown", onPointerDown)
    document.addEventListener("keydown", onKeyDown)
    return () => {
      window.cancelAnimationFrame(raf)
      document.removeEventListener("mousedown", onPointerDown)
      document.removeEventListener("keydown", onKeyDown)
    }
  }, [menuState])

  const openMenuAt = useCallback(
    (conv: Conversation, rect: DOMRect, triggerEl: HTMLElement | null) => {
      const vw = typeof window !== "undefined" ? window.innerWidth : 1280
      const vh = typeof window !== "undefined" ? window.innerHeight : 800
      const menuW = 186
      const menuH = 264
      const left = Math.max(8, Math.min(rect.right - menuW, vw - menuW - 8))
      const top =
        rect.bottom + 4 + menuH <= vh
          ? rect.bottom + 4
          : Math.max(8, rect.top - menuH - 4)
      setMenuState({ conv, left, top, triggerEl })
    },
    [],
  )

  const handleCreateTopicConversation = useCallback(async () => {
    if (!notebookId || creating) return
    setCreating(true)
    setActionNotice(null)
    try {
      const created = await createConversation(notebookId, {
        title: DEFAULT_UNTITLED_CONVERSATION,
      })
      const withMeta: Conversation = isServerMetaMissing(created)
        ? { ...created, is_primary: false, pinned: false }
        : created
      setConversations((prev) =>
        sortByUpdatedDesc([withMeta, ...prev.filter((c) => c.id !== withMeta.id)]),
      )
      onOpenRegularConversation?.(withMeta)
    } catch (err) {
      setActionNotice(formatErrorMessage(err, "新建专题会话失败。"))
    } finally {
      setCreating(false)
    }
  }, [creating, notebookId, onOpenRegularConversation])

  const handleSetPrimary = useCallback(
    async (conv: Conversation) => {
      setMenuState(null)
      setActionNotice(null)
      setMetaWrites(n=>n+1)
      try {
        const updated = await setPrimaryConversation(notebookId, conv.id)
        setConversations((prev) =>
          prev.map((item) => ({
            ...item,
            is_primary: item.id === updated.id,
          })),
        )
        onConversationMetaChanged?.(updated)
      } catch (err) {
        const status = (err as { status?: number })?.status
        if (status === 404 || status === 405) {
          const ov = loadLocalOverrides(notebookId)
          saveLocalOverrides(notebookId, { ...ov, primaryId: conv.id })
          const next = conversations.map((item) => ({
            ...item,
            is_primary: item.id === conv.id,
          }))
          setConversations(next)
          const updated = next.find((item) => item.id === conv.id)
          if (updated) onConversationMetaChanged?.(updated)
          return
        }
        setActionNotice(formatErrorMessage(err, "设置课程主对话失败。"))
      } finally { setMetaWrites(n=>n-1) }
    },
    [conversations, notebookId, onConversationMetaChanged],
  )

  const handleTogglePin = useCallback(
    async (conv: Conversation) => {
      const nextPinned = !Boolean(conv.pinned)
      setMenuState(null)
      setActionNotice(null)
      setMetaWrites(n=>n+1)
      try {
        const updated = await updateConversation(notebookId, conv.id, {
          pinned: nextPinned,
        })
        setConversations((prev) =>
          prev.map((item) =>
            item.id === updated.id ? { ...item, ...updated, pinned: nextPinned } : item,
          ),
        )
        onConversationMetaChanged?.({ ...conv, ...updated, pinned: nextPinned })
      } catch (err) {
        const status = (err as { status?: number })?.status
        if (status === 404 || status === 405 || status === 422) {
          const ov = loadLocalOverrides(notebookId)
          const pinnedSet = new Set(ov.pinnedIds ?? [])
          if (nextPinned) pinnedSet.add(conv.id)
          else pinnedSet.delete(conv.id)
          saveLocalOverrides(notebookId, { ...ov, pinnedIds: [...pinnedSet] })
          const updated = { ...conv, pinned: nextPinned }
          setConversations((prev) => prev.map((c) => (c.id === conv.id ? updated : c)))
          onConversationMetaChanged?.(updated)
          return
        }
        setActionNotice(formatErrorMessage(err, "置顶操作失败。"))
      } finally { setMetaWrites(n=>n-1) }
    },
    [notebookId, onConversationMetaChanged],
  )

  const handleExportMarkdown = useCallback(
    async (conv: Conversation) => {
      setMenuState(null)
      setActionNotice(null)
      try {
        const msgs = await listConversationMessages(notebookId, conv.id)
        const header = `# ${conv.title || DEFAULT_UNTITLED_CONVERSATION}\n\n> 更新时间：${formatTimestamp(conv.updated_at)}\n`
        const body = msgs.map(serializeMessageToMarkdown).join("\n\n---\n\n")
        triggerMarkdownDownload(conv.title || "conversation", `${header}\n${body}\n`)
      } catch (err) {
        setActionNotice(formatErrorMessage(err, "导出 Markdown 失败。"))
      }
    },
    [notebookId],
  )

  const handleConfirmDelete = useCallback(
    async (conversationId: string) => {
      if (deletingBusy) return
      setDeletingBusy(true)
      setActionNotice(null)
      try {
        await deleteConversation(notebookId, conversationId)
        setConversations((prev) => prev.filter((c) => c.id !== conversationId))
        setPendingDeleteId(null)
        onConversationDeleted?.(conversationId)
      } catch (err) {
        const status = (err as { status?: number })?.status
        if (status === 404 || status === 405) {
          setActionNotice("删除会话接口将在对话数据升级（Migration 23）启用后生效。")
        } else {
          setActionNotice(formatErrorMessage(err, "删除会话失败。"))
        }
        setPendingDeleteId(null)
      } finally {
        setDeletingBusy(false)
      }
    },
    [deletingBusy, notebookId, onConversationDeleted],
  )

  const commitRename = useCallback(
    async (conv: Conversation) => {
      const cleaned = renameDraft.trim()
      if (!cleaned || cleaned === conv.title) {
        setRenamingId(null)
        return
      }
      setRenamingBusy(true)
      setActionNotice(null)
      try {
        const updated = await updateConversation(notebookId, conv.id, {
          title: cleaned,
        })
        const merged = { ...conv, ...updated }
        setConversations((prev) =>
          prev.map((item) => (item.id === conv.id ? merged : item)),
        )
        onConversationRenamed?.(merged)
        setRenamingId(null)
      } catch (err) {
        setActionNotice(formatErrorMessage(err, "重命名会话失败。"))
      } finally {
        setRenamingBusy(false)
      }
    },
    [notebookId, onConversationRenamed, renameDraft],
  )

  const filteredGroups = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    const matching = q
      ? conversations.filter((c) => c.title.toLowerCase().includes(q))
      : conversations

    const pinnedTop: Conversation[] = []
    const today: Conversation[] = []
    const week: Conversation[] = []
    const older: Conversation[] = []
    const nowMs = Date.now()

    for (const c of matching) {
      if (c.is_primary || c.pinned) {
        pinnedTop.push(c)
        continue
      }
      const bucket = classifyDateBucket(c.updated_at || c.created_at, nowMs)
      if (bucket === "today") today.push(c)
      else if (bucket === "week") week.push(c)
      else older.push(c)
    }

    pinnedTop.sort((a, b) => {
      if (Boolean(a.is_primary) !== Boolean(b.is_primary)) {
        return a.is_primary ? -1 : 1
      }
      return (b.updated_at || "").localeCompare(a.updated_at || "")
    })

    const groups: { id: string; label: string; items: Conversation[] }[] = []
    if (pinnedTop.length > 0) groups.push({ id: "pinned", label: "主对话与置顶", items: pinnedTop })
    if (today.length > 0) groups.push({ id: "today", label: "今天", items: today })
    if (week.length > 0) groups.push({ id: "week", label: "近 7 天", items: week })
    if (older.length > 0) groups.push({ id: "older", label: "更早", items: older })
    return groups
  }, [conversations, searchQuery])

  const handleMenuKeyDown = useCallback((ev: KeyboardEvent<HTMLDivElement>) => {
    const el = menuRef.current
    if (!el) return
    const items = Array.from(
      el.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'),
    )
    if (items.length === 0) return
    const idx = items.indexOf(document.activeElement as HTMLButtonElement)
    let nextIdx: number | null = null
    if (ev.key === "ArrowDown") nextIdx = idx === -1 ? 0 : (idx + 1) % items.length
    else if (ev.key === "ArrowUp") nextIdx = idx === -1 ? items.length - 1 : (idx - 1 + items.length) % items.length
    else if (ev.key === "Home") nextIdx = 0
    else if (ev.key === "End") nextIdx = items.length - 1
    if (nextIdx !== null) {
      ev.preventDefault()
      items[nextIdx]?.focus()
    }
  }, [])

  return (
    <div className="sn-conv-drawer" data-testid="left-conversations-drawer">
      <div className="sn-conv-drawer-tools">
        <div className="sn-conv-create-row">
          <button
            type="button"
            className="sn-btn sn-btn-secondary sn-conv-drawer-new-btn"
            disabled={!notebookId || creating}
            onClick={() => void handleCreateTopicConversation()}
          >
            <SquarePen size={16} aria-hidden="true" />
            <span>{creating ? "创建中…" : "新建专题会话"}</span>
          </button>
          <button type="button" className="sn-btn sn-btn-secondary" onClick={sync.refresh}>刷新同步</button>
        </div>
        <div className="sn-conv-drawer-search">
          <Search size={13} className="sn-conv-drawer-search-icon" aria-hidden="true" />
          <input
            type="search"
            className="sn-conv-drawer-search-input"
            aria-label="搜索课程对话"
            placeholder="搜索历史对话…"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
        </div>
      </div>

      {actionNotice && (
        <div className="sn-conv-drawer-notice" role="status">
          <span>{actionNotice}</span>
          <button
            type="button"
            className="sn-icon-btn"
            aria-label="关闭提示"
            onClick={() => setActionNotice(null)}
          >
            ×
          </button>
        </div>
      )}

      {pendingDeleteId && (() => {
        const target = conversations.find((c) => c.id === pendingDeleteId)
        if (!target) return null
        return (
          <div className="sn-conv-drawer-confirm" role="alertdialog" aria-label="确认删除会话">
            <span>删除「{target.title}」？</span>
            <div className="sn-conv-drawer-confirm-actions">
              <button
                type="button"
                className="sn-btn sn-btn-sm sn-btn-danger"
                disabled={deletingBusy}
                onClick={() => void handleConfirmDelete(target.id)}
              >
                {deletingBusy ? "删除中…" : "确认删除"}
              </button>
              <button
                type="button"
                className="sn-btn sn-btn-sm sn-btn-secondary"
                disabled={deletingBusy}
                onClick={() => setPendingDeleteId(null)}
              >
                取消
              </button>
            </div>
          </div>
        )
      })()}

      {loading && conversations.length === 0 ? (
        <div className="sn-empty-inline" role="status">
          正在加载对话…
        </div>
      ) : error && conversations.length === 0 ? (
        <div className="sn-empty-inline">
          <p>{error}</p>
          <button type="button" className="sn-btn sn-btn-secondary sn-btn-sm" onClick={refreshList}>
            重试
          </button>
        </div>
      ) : filteredGroups.length === 0 ? (
        <div className="sn-empty-inline">
          {searchQuery.trim()
            ? "未找到匹配的课程对话。"
            : "暂无对话，点击上方「新建专题会话」开始。"}
        </div>
      ) : (
        <div className="sn-conv-drawer-groups" aria-label="全部会话">
          {filteredGroups.map((group) => (
            <section key={group.id} className="sn-conv-drawer-group" aria-label={group.label}>
              <div className="sn-conv-drawer-group-title">{group.label}</div>
              <ul className="sn-conv-drawer-list">
                {group.items.map((conv) => {
                  const isActive = activeConversationId === conv.id
                  const isOpen = openConversationIds?.has(conv.id) ?? false
                  const isStreaming = streamingConversationIds?.has(conv.id) ?? false
                  const isRenaming = renamingId === conv.id
                  return (
                    <li
                      key={conv.id}
                      className={`sn-conv-drawer-row${isActive ? " is-active" : ""}${isOpen ? " is-open" : ""}`}
                      data-conversation-row-id={conv.id}
                      data-primary={conv.is_primary ? "true" : "false"}
                      onContextMenu={(ev) => {
                        ev.preventDefault()
                        openMenuAt(conv, ev.currentTarget.getBoundingClientRect(), ev.currentTarget)
                      }}
                    >
                      {isRenaming ? (
                        <form
                          className="sn-conv-drawer-rename-form"
                          onSubmit={(ev) => {
                            ev.preventDefault()
                            void commitRename(conv)
                          }}
                        >
                          <input
                            ref={renameInputRef}
                            type="text"
                            className="sn-conv-drawer-rename-input"
                            aria-label={`编辑会话名称 ${conv.title}`}
                            maxLength={MAX_TITLE_LENGTH}
                            disabled={renamingBusy}
                            value={renameDraft}
                            onChange={(e) => setRenameDraft(e.target.value)}
                            onBlur={() => void commitRename(conv)}
                            onKeyDown={(e) => {
                              if (e.key === "Escape") {
                                e.preventDefault()
                                setRenamingId(null)
                              }
                            }}
                          />
                        </form>
                      ) : (
                        <>
                          <button
                            type="button"
                            className="sn-conv-drawer-row-btn"
                            aria-current={isActive ? "true" : undefined}
                            title={`${conv.title} · ${formatTimestamp(conv.updated_at || conv.created_at)}`}
                            onClick={() => onOpenConversation?.(conv)}
                            onAuxClick={e=>{if(e.button===1)onOpenRegularConversation?.(conv)}}
                            onDoubleClick={() => onOpenRegularConversation?.(conv)}
                          >
                            <span className="sn-conv-drawer-row-main">
                                <MessagesSquare size={15} aria-hidden="true"/>
                              {isStreaming && (
                                <span
                                  className="sn-conv-drawer-streaming-dot"
                                  aria-label="正在生成"
                                  title="正在生成回答"
                                />
                              )}
                              <span className="sn-conv-drawer-row-title">{conv.title}</span>
                              <DraftBadge conversation={conv}/>
                              {conv.is_primary && (
                                <span className="sn-conv-drawer-badge is-primary">主对话</span>
                              )}
                              {!conv.is_primary && conv.pinned && (
                                <span className="sn-conv-drawer-badge">置顶</span>
                              )}
                              {conv.parent_conversation_id && (
                                <span className="sn-conv-drawer-badge">分支</span>
                              )}
                            </span>
                          </button>

                          <button
                            type="button"
                            className="sn-conv-drawer-more-btn"
                            aria-label="更多会话操作"
                            title={`更多操作：${conv.title}`}
                            aria-haspopup="menu"
                            aria-expanded={menuState?.conv.id === conv.id}
                            onClick={(ev) => {
                              ev.stopPropagation()
                              if (menuState?.conv.id === conv.id) {
                                setMenuState(null)
                                return
                              }
                              openMenuAt(conv, ev.currentTarget.getBoundingClientRect(), ev.currentTarget)
                            }}
                          >
                            <MoreHorizontal size={14} aria-hidden="true" />
                          </button>
                        </>
                      )}
                    </li>
                  )
                })}
              </ul>
            </section>
          ))}
        </div>
      )}

      {menuState && (
        <div
          ref={menuRef}
          className="sn-tab-menu sn-conv-drawer-menu sn-view-fade"
          role="menu"
          aria-label={`${menuState.conv.title} 操作菜单`}
          style={{ left: `${menuState.left}px`, top: `${menuState.top}px` }}
          onKeyDown={handleMenuKeyDown}
        >
          <button
            ref={firstMenuItemRef}
            type="button"
            role="menuitem"
            className="sn-tab-menu-item"
            onClick={() => {
              const target = menuState.conv
              setMenuState(null)
              onOpenRegularConversation?.(target)
            }}
          >
            <span>在新标签打开</span>
          </button>
          {onSplitOpenConversation && (
            <button
              type="button"
              role="menuitem"
              className="sn-tab-menu-item"
              onClick={() => {
                const target = menuState.conv
                setMenuState(null)
                onSplitOpenConversation(target)
              }}
            >
              <span>分屏打开</span>
            </button>
          )}
          <button
            type="button"
            role="menuitem"
            className="sn-tab-menu-item"
            disabled={Boolean(menuState.conv.is_primary)}
            onClick={() => void handleSetPrimary(menuState.conv)}
          >
            <span>{menuState.conv.is_primary ? "已是课程主对话" : "设为课程主对话"}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="sn-tab-menu-item"
            onClick={() => void handleTogglePin(menuState.conv)}
          >
            <span>{menuState.conv.pinned ? "取消置顶" : "置顶"}</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="sn-tab-menu-item"
            onClick={() => {
              const target = menuState.conv
              setMenuState(null)
              setRenameDraft(target.title)
              setRenamingId(target.id)
            }}
          >
            <span>重命名</span>
          </button>
          <button
            type="button"
            role="menuitem"
            className="sn-tab-menu-item"
            data-exam-export="md"
            onClick={() => void handleExportMarkdown(menuState.conv)}
          >
            <span>导出 Markdown</span>
          </button>
          <div className="sn-tab-menu-sep" role="separator" />
          <button
            type="button"
            role="menuitem"
            className="sn-tab-menu-item is-danger"
            onClick={() => {
              const target = menuState.conv
              setMenuState(null)
              setPendingDeleteId(target.id)
            }}
          >
            <span>删除</span>
          </button>
        </div>
      )}
    </div>
  )
}
