import { useEffect, useRef, useState } from "react"
import { IconChat, IconEdit, IconPlus, IconRefresh } from "../icons"
import {
  createConversation,
  formatCitationLocator,
  formatErrorMessage,
  formatTimestamp,
  getTurnModeLabel,
  isAbortError,
  listConversationMessages,
  listConversations,
  MAX_TITLE_LENGTH,
  sortByUpdatedDesc,
  sortMessagesByPosition,
  updateConversation,
  validateOptionalTitle,
} from "./api"
import { SafeMarkdownContent } from "./SafeMarkdownContent"
import { parseHistoryMessageContent } from "./turnStream"
import type {
  Conversation,
  ConversationsPanelProps,
  HistoryMessage,
} from "./types"
import "./journal.css"

interface ConversationsState {
  notebookId: string
  conversations: Conversation[]
  loadingList: boolean
  listError: string | null
  selectedConversationId: string | null
  createTitle: string
  creating: boolean
  createError: string | null
  messagesConversationId: string | null
  messages: HistoryMessage[]
  loadingMessages: boolean
  messagesError: string | null
}

function createInitialConversationsState(
  notebookId: string,
): ConversationsState {
  return {
    notebookId,
    conversations: [],
    loadingList: Boolean(notebookId),
    listError: null,
    selectedConversationId: null,
    createTitle: "",
    creating: false,
    createError: null,
    messagesConversationId: null,
    messages: [],
    loadingMessages: false,
    messagesError: null,
  }
}

export function ConversationsPanel({
  notebookId,
  refreshVersion = 0,
  openConversationIds,
  activeConversationId,
  onOpenConversation,
  onPinConversation,
  onConversationsLoaded,
  onConversationRenamed,
}: ConversationsPanelProps) {
  const [state, setState] = useState<ConversationsState>(() =>
    createInitialConversationsState(notebookId),
  )
  const [listAttempt, setListAttempt] = useState(0)
  const [messagesAttempt, setMessagesAttempt] = useState(0)
  const [renamingId, setRenamingId] = useState<string | null>(null)
  const [renameDraft, setRenameDraft] = useState("")
  const [renamingBusy, setRenamingBusy] = useState(false)
  const renameInputRef = useRef<HTMLInputElement | null>(null)

  const activeNotebookRef = useRef(notebookId)
  activeNotebookRef.current = notebookId

  const activeConversationRef = useRef<string | null>(null)
  const createAbortRef = useRef<AbortController | null>(null)
  const onLoadedRef = useRef(onConversationsLoaded)
  onLoadedRef.current = onConversationsLoaded
  const onOpenConversationRef = useRef(onOpenConversation)
  onOpenConversationRef.current = onOpenConversation
  const conversationsRef = useRef<Conversation[]>([])

  const hubMode = Boolean(onOpenConversation)

  useEffect(() => {
    return () => {
      createAbortRef.current?.abort()
      createAbortRef.current = null
    }
  }, [notebookId])

  useEffect(() => {
    activeNotebookRef.current = notebookId

    if (!notebookId) {
      activeConversationRef.current = null
      setState(createInitialConversationsState(""))
      return
    }

    const controller = new AbortController()
    const targetNotebookId = notebookId

    setState((prev) => {
      if (prev.notebookId !== targetNotebookId) {
        return createInitialConversationsState(targetNotebookId)
      }
      return {
        ...prev,
        loadingList: true,
        listError: null,
      }
    })

    listConversations(targetNotebookId, controller.signal)
      .then((items) => {
        if (
          controller.signal.aborted ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return
        }
        const scoped = sortByUpdatedDesc(
          items.filter((item) => item.notebook_id === targetNotebookId),
        )
        onLoadedRef.current?.(scoped)
        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            activeNotebookRef.current !== targetNotebookId
          ) {
            return prev
          }
          const preserved = prev.selectedConversationId
            ? scoped.find((item) => item.id === prev.selectedConversationId) ??
              null
            : null
          const nextSelected = preserved ?? scoped[0] ?? null
          const nextSelectedId = nextSelected ? nextSelected.id : null
          return {
            ...prev,
            conversations: scoped,
            loadingList: false,
            listError: null,
            selectedConversationId: nextSelectedId,
            messagesConversationId:
              prev.messagesConversationId === nextSelectedId
                ? prev.messagesConversationId
                : null,
            messages:
              prev.messagesConversationId === nextSelectedId
                ? prev.messages
                : [],
            messagesError:
              prev.messagesConversationId === nextSelectedId
                ? prev.messagesError
                : null,
          }
        })
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          isAbortError(error) ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return
        }
        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            activeNotebookRef.current !== targetNotebookId
          ) {
            return prev
          }
          return {
            ...prev,
            loadingList: false,
            listError: formatErrorMessage(error, "读取会话失败，请重试。"),
          }
        })
      })

    return () => {
      controller.abort()
    }
  }, [notebookId, listAttempt, refreshVersion])

  const effective =
    state.notebookId === notebookId
      ? state
      : createInitialConversationsState(notebookId)
  conversationsRef.current = effective.conversations

  const selectedConversation = effective.selectedConversationId
    ? effective.conversations.find(
        (item) =>
          item.id === effective.selectedConversationId &&
          item.notebook_id === notebookId,
      ) ?? null
    : null

  const selectedConversationId = selectedConversation?.id ?? null
  activeConversationRef.current = selectedConversationId

  // Standalone legacy fallback: fetch messages only when hubMode is off.
  useEffect(() => {
    if (hubMode || !notebookId || !selectedConversationId) {
      return
    }

    const controller = new AbortController()
    const targetNotebookId = notebookId
    const targetConversationId = selectedConversationId

    setState((prev) => {
      if (
        prev.notebookId !== targetNotebookId ||
        prev.selectedConversationId !== targetConversationId
      ) {
        return prev
      }
      return {
        ...prev,
        messagesConversationId: targetConversationId,
        messages: [],
        loadingMessages: true,
        messagesError: null,
      }
    })

    listConversationMessages(
      targetNotebookId,
      targetConversationId,
      controller.signal,
    )
      .then((items) => {
        if (
          controller.signal.aborted ||
          activeNotebookRef.current !== targetNotebookId ||
          activeConversationRef.current !== targetConversationId
        ) {
          return
        }
        const ordered = sortMessagesByPosition(
          items.filter((item) => item.conversation_id === targetConversationId),
        )
        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            prev.selectedConversationId !== targetConversationId
          ) {
            return prev
          }
          return {
            ...prev,
            messagesConversationId: targetConversationId,
            messages: ordered,
            loadingMessages: false,
            messagesError: null,
          }
        })
      })
      .catch((error: unknown) => {
        if (
          controller.signal.aborted ||
          isAbortError(error) ||
          activeNotebookRef.current !== targetNotebookId ||
          activeConversationRef.current !== targetConversationId
        ) {
          return
        }
        setState((prev) => {
          if (
            prev.notebookId !== targetNotebookId ||
            prev.selectedConversationId !== targetConversationId
          ) {
            return prev
          }
          return {
            ...prev,
            messagesConversationId: targetConversationId,
            loadingMessages: false,
            messagesError: formatErrorMessage(
              error,
              "读取历史消息失败，请重试。",
            ),
          }
        })
      })

    return () => {
      controller.abort()
    }
  }, [hubMode, notebookId, selectedConversationId, messagesAttempt])

  async function handleCreateConversation(
    event: React.FormEvent<HTMLFormElement>,
  ) {
    event.preventDefault()
    if (
      !notebookId ||
      state.notebookId !== notebookId ||
      activeNotebookRef.current !== notebookId ||
      effective.creating
    ) {
      return
    }

    const titleCheck = validateOptionalTitle(effective.createTitle)
    if (!titleCheck.ok) {
      setState((prev) =>
        prev.notebookId === notebookId
          ? { ...prev, createError: titleCheck.message }
          : prev,
      )
      return
    }

    const targetNotebookId = notebookId
    createAbortRef.current?.abort()
    const controller = new AbortController()
    createAbortRef.current = controller

    setState((prev) =>
      prev.notebookId === targetNotebookId
        ? { ...prev, creating: true, createError: null }
        : prev,
    )

    try {
      const created = await createConversation(
        targetNotebookId,
        titleCheck.value !== undefined ? { title: titleCheck.value } : {},
        controller.signal,
      )

      if (
        controller.signal.aborted ||
        activeNotebookRef.current !== targetNotebookId ||
        created.notebook_id !== targetNotebookId
      ) {
        return
      }

      const nextList = sortByUpdatedDesc([
        created,
        ...conversationsRef.current.filter(
          (item) =>
            item.notebook_id === targetNotebookId && item.id !== created.id,
        ),
      ])

      setState((prev) => {
        if (
          prev.notebookId !== targetNotebookId ||
          activeNotebookRef.current !== targetNotebookId
        ) {
          return prev
        }
        return {
          ...prev,
          conversations: sortByUpdatedDesc([
            created,
            ...prev.conversations.filter((item) => item.id !== created.id),
          ]),
          selectedConversationId: created.id,
          createTitle: "",
          creating: false,
          createError: null,
          messagesConversationId: created.id,
          messages: [],
          loadingMessages: !hubMode,
          messagesError: null,
        }
      })

      onLoadedRef.current?.(nextList)
      onOpenConversationRef.current?.(created)
    } catch (error: unknown) {
      if (
        controller.signal.aborted ||
        isAbortError(error) ||
        activeNotebookRef.current !== targetNotebookId
      ) {
        return
      }
      setState((prev) =>
        prev.notebookId === targetNotebookId
          ? {
              ...prev,
              creating: false,
              createError: formatErrorMessage(error, "创建会话失败，请重试。"),
            }
          : prev,
      )
    } finally {
      if (createAbortRef.current === controller) {
        createAbortRef.current = null
      }
    }
  }

  function selectConversation(conversation: Conversation) {
    if (
      conversation.notebook_id !== notebookId ||
      state.notebookId !== notebookId
    ) {
      return
    }
    if (onOpenConversation) {
      onOpenConversation(conversation)
      return
    }
    setState((prev) => {
      if (prev.notebookId !== notebookId) return prev
      if (prev.selectedConversationId === conversation.id) return prev
      return {
        ...prev,
        selectedConversationId: conversation.id,
        messagesConversationId: conversation.id,
        messages: [],
        loadingMessages: true,
        messagesError: null,
      }
    })
  }

  if (hubMode) {
    return (
      <section
        className="sn-journal sn-conversations-panel sn-conversations-hub"
        aria-label="课程会话列表"
      >
        <div className="sn-journal-toolbar">
          <form
            className="sn-journal-hub-create"
            onSubmit={(event) => void handleCreateConversation(event)}
          >
            <input
              type="text"
              className="sn-journal-input sn-journal-input-compact"
              aria-label="新会话标题"
              placeholder="输入新会话标题（可选）"
              maxLength={MAX_TITLE_LENGTH}
              disabled={!notebookId || effective.loadingList || effective.creating}
              value={effective.createTitle}
              onChange={(event) => {
                const value = event.target.value
                setState((prev) =>
                  prev.notebookId === notebookId
                    ? { ...prev, createTitle: value, createError: null }
                    : prev,
                )
              }}
            />
            <button
              type="submit"
              className="sn-journal-btn sn-journal-btn-primary"
              disabled={!notebookId || effective.loadingList || effective.creating}
            >
              <IconPlus size={14} />
              <span>{effective.creating ? "创建中…" : "新建会话"}</span>
            </button>
          </form>

          <button
            type="button"
            className="sn-journal-btn"
            disabled={!notebookId || effective.loadingList}
            onClick={() => setListAttempt((count) => count + 1)}
          >
            <IconRefresh size={13} />
            <span>刷新</span>
          </button>
        </div>

        {effective.createError && (
          <div className="sn-journal-rail-state">
            <div className="sn-journal-alert" role="alert">
              <span>{effective.createError}</span>
            </div>
          </div>
        )}

        <div className="sn-journal-hub-body">
          {!notebookId ? (
            <div className="sn-journal-empty">
              <p>未选择课程</p>
            </div>
          ) : effective.loadingList ? (
            <div className="sn-journal-empty" role="status">
              <p>正在加载会话…</p>
            </div>
          ) : effective.listError ? (
            <div className="sn-journal-empty">
              <div className="sn-journal-alert" role="alert">
                <span>{effective.listError}</span>
                <button
                  type="button"
                  className="sn-journal-btn"
                  onClick={() => setListAttempt((count) => count + 1)}
                >
                  重试
                </button>
              </div>
            </div>
          ) : effective.conversations.length === 0 ? (
            <div className="sn-journal-empty">
              <p>当前课程暂无会话，点击「新建会话」可创建并打开独立标签页。</p>
            </div>
          ) : (
            <ul className="sn-journal-hub-list" aria-label="全部会话">
              {effective.conversations.map((conversation) => {
                const isOpen = openConversationIds?.has(conversation.id) ?? false
                const isActive = activeConversationId === conversation.id
                const isRenaming = renamingId === conversation.id
                return (
                  <li key={conversation.id} className="sn-journal-hub-item">
                    {isRenaming ? (
                      <form
                        className="sn-journal-hub-rename-form"
                        onSubmit={async (event) => {
                          event.preventDefault()
                          const cleaned = renameDraft.trim()
                          if (!cleaned || renamingBusy) {
                            setRenamingId(null)
                            return
                          }
                          setRenamingBusy(true)
                          try {
                            const updated = await updateConversation(
                              notebookId,
                              conversation.id,
                              { title: cleaned },
                            )
                            setState((prev) =>
                              prev.notebookId === notebookId
                                ? {
                                    ...prev,
                                    conversations: prev.conversations.map((c) =>
                                      c.id === updated.id ? updated : c,
                                    ),
                                  }
                                : prev,
                            )
                            onConversationRenamed?.(updated)
                            setRenamingId(null)
                          } catch (err) {
                            setState((prev) =>
                              prev.notebookId === notebookId
                                ? {
                                    ...prev,
                                    createError: formatErrorMessage(
                                      err,
                                      "重命名会话失败，请重试。",
                                    ),
                                  }
                                : prev,
                            )
                          } finally {
                            setRenamingBusy(false)
                          }
                        }}
                      >
                        <input
                          ref={renameInputRef}
                          type="text"
                          className="sn-journal-input sn-journal-input-compact"
                          aria-label={`编辑会话名称 ${conversation.title}`}
                          maxLength={MAX_TITLE_LENGTH}
                          disabled={renamingBusy}
                          value={renameDraft}
                          onChange={(e) => setRenameDraft(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Escape") {
                              e.preventDefault()
                              setRenamingId(null)
                            }
                          }}
                        />
                        <button
                          type="submit"
                          className="sn-journal-btn sn-journal-btn-primary"
                          disabled={renamingBusy}
                        >
                          保存
                        </button>
                        <button
                          type="button"
                          className="sn-journal-btn"
                          disabled={renamingBusy}
                          onClick={() => setRenamingId(null)}
                        >
                          取消
                        </button>
                      </form>
                    ) : (
                      <>
                        <button
                          type="button"
                          className={`sn-journal-hub-row${isActive ? " is-active" : ""}`}
                          onClick={() => selectConversation(conversation)}
                          onDoubleClick={() => onPinConversation?.(conversation)}
                        >
                          <span className="sn-journal-hub-icon" aria-hidden="true">
                            <IconChat size={16} />
                          </span>
                          <span className="sn-journal-hub-text">
                            <span className="sn-journal-hub-title">
                              {conversation.title}
                            </span>
                            <span className="sn-journal-item-meta sn-mono">
                              {formatTimestamp(conversation.updated_at)}
                            </span>
                          </span>
                          <span className="sn-journal-hub-action">
                            {isOpen ? (
                              <span className="sn-journal-open-tag">
                                {isActive ? "当前标签" : "已打开"}
                              </span>
                            ) : (
                              <span className="sn-journal-open-hint">打开标签</span>
                            )}
                          </span>
                        </button>
                        <button
                          type="button"
                          className="sn-journal-hub-rename-btn"
                          aria-label="重命名"
                          title={`重命名会话：${conversation.title}`}
                          onClick={() => {
                            setRenamingId(conversation.id)
                            setRenameDraft(conversation.title)
                            window.requestAnimationFrame(() => {
                              renameInputRef.current?.focus()
                              renameInputRef.current?.select()
                            })
                          }}
                        >
                          <IconEdit size={13} />
                        </button>
                      </>
                    )}
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </section>
    )
  }

  const visibleMessages =
    selectedConversation &&
    effective.messagesConversationId === selectedConversation.id
      ? effective.messages
      : []

  const isLoadingSelectedMessages =
    Boolean(selectedConversation) &&
    (effective.loadingMessages ||
      effective.messagesConversationId !== selectedConversation?.id)

  return (
    <section className="sn-journal sn-conversations-panel" aria-label="课程会话">
      <aside className="sn-journal-rail" aria-label="会话列表">
        <div className="sn-journal-rail-header">
          <h2 className="sn-journal-heading">会话</h2>
        </div>

        <form
          className="sn-journal-create-bar"
          onSubmit={(event) => void handleCreateConversation(event)}
        >
          <input
            type="text"
            className="sn-journal-input sn-journal-input-compact"
            aria-label="新会话标题"
            placeholder="标题（可选）"
            maxLength={MAX_TITLE_LENGTH}
            disabled={!notebookId || effective.loadingList || effective.creating}
            value={effective.createTitle}
            onChange={(event) => {
              const value = event.target.value
              setState((prev) =>
                prev.notebookId === notebookId
                  ? { ...prev, createTitle: value, createError: null }
                  : prev,
              )
            }}
          />
          <button
            type="submit"
            className="sn-journal-btn sn-journal-btn-primary"
            disabled={!notebookId || effective.loadingList || effective.creating}
          >
            {effective.creating ? "创建中…" : "新建会话"}
          </button>
        </form>

        {effective.createError && (
          <div className="sn-journal-rail-state">
            <div className="sn-journal-alert" role="alert">
              <span>{effective.createError}</span>
            </div>
          </div>
        )}

        <div className="sn-journal-list-wrap">
          {effective.loadingList ? (
            <div className="sn-journal-rail-state" role="status">
              <p>正在加载会话…</p>
            </div>
          ) : effective.listError ? (
            <div className="sn-journal-rail-state">
              <div className="sn-journal-alert" role="alert">
                <span>{effective.listError}</span>
                <button
                  type="button"
                  className="sn-journal-btn"
                  onClick={() => setListAttempt((count) => count + 1)}
                >
                  重试
                </button>
              </div>
            </div>
          ) : effective.conversations.length === 0 ? (
            <div className="sn-journal-rail-state">
              <p>暂无会话</p>
            </div>
          ) : (
            <ul className="sn-journal-list">
              {effective.conversations.map((conversation) => {
                const isSelected =
                  effective.selectedConversationId === conversation.id
                return (
                  <li key={conversation.id}>
                    <button
                      type="button"
                      className="sn-journal-item-btn"
                      aria-current={isSelected ? "true" : undefined}
                      onClick={() => selectConversation(conversation)}
                    >
                      <span className="sn-journal-item-title">
                        {conversation.title}
                      </span>
                      <span className="sn-journal-item-meta">
                        {formatTimestamp(conversation.updated_at)}
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </aside>

      <div className="sn-journal-main">
        {!notebookId ? (
          <div className="sn-journal-empty">
            <p>未选择课程</p>
          </div>
        ) : selectedConversation ? (
          <>
            <div className="sn-journal-toolbar">
              <h3 className="sn-journal-conv-title">
                {selectedConversation.title}
              </h3>
              <div className="sn-journal-toolbar-group">
                <span className="sn-journal-status">
                  {formatTimestamp(selectedConversation.updated_at)}
                </span>
                <button
                  type="button"
                  className="sn-journal-btn"
                  disabled={isLoadingSelectedMessages}
                  onClick={() => setMessagesAttempt((count) => count + 1)}
                >
                  刷新
                </button>
              </div>
            </div>

            <div className="sn-journal-messages-wrap">
              {isLoadingSelectedMessages ? (
                <div className="sn-journal-empty" role="status">
                  <p>正在加载历史消息…</p>
                </div>
              ) : effective.messagesError ? (
                <div className="sn-journal-empty">
                  <div className="sn-journal-alert" role="alert">
                    <span>{effective.messagesError}</span>
                    <button
                      type="button"
                      className="sn-journal-btn"
                      onClick={() => setMessagesAttempt((count) => count + 1)}
                    >
                      重试
                    </button>
                  </div>
                </div>
              ) : visibleMessages.length === 0 ? (
                <div className="sn-journal-empty">
                  <p>暂无历史消息</p>
                </div>
              ) : (
                <ol className="sn-journal-messages" aria-label="历史消息">
                  {visibleMessages.map((message) => {
                    const parsed = parseHistoryMessageContent(message.content_json)
                    return (
                      <li
                        key={message.id}
                        className="sn-journal-message"
                        data-role={message.role}
                        data-position={message.position}
                      >
                        <div className="sn-journal-message-head">
                          <span className="sn-journal-message-role">
                            {message.role === "user" ? "用户" : "助手"}
                          </span>
                          <span className="sn-journal-item-meta">
                            #{message.position} ·{" "}
                            {formatTimestamp(message.created_at)}
                          </span>
                        </div>

                        {message.role === "assistant" ? (
                          parsed.kind === "v1" ? (
                            <SafeMarkdownContent content={parsed.text} />
                          ) : parsed.kind === "v3" ? (
                            <div className="sn-journal-answer-v3">
                              <span className="sn-journal-msg-badge">
                                {getTurnModeLabel(parsed.answer.mode)}
                              </span>
                              {parsed.answer.blocks.map((block, idx) =>
                                block.kind === "markdown" ? (
                                  <div key={idx} className="sn-journal-answer-part">
                                    <SafeMarkdownContent content={block.markdown} />
                                  </div>
                                ) : (
                                  <div key={idx} className="sn-journal-status">
                                    [{"title" in block && block.title ? block.title : block.kind}]
                                  </div>
                                ),
                              )}
                              {parsed.answer.citations.length > 0 && (
                                <div className="sn-journal-status">
                                  引用：
                                  {parsed.answer.citations
                                    .map(
                                      (c) =>
                                        `${c.citation_id} ${c.filename} (${formatCitationLocator(c.locator)})`,
                                    )
                                    .join("；")}
                                </div>
                              )}
                            </div>
                          ) : parsed.kind === "v4" ? (
                            <div className="sn-journal-answer-v4">
                              <span className="sn-journal-msg-badge">
                                {getTurnModeLabel(parsed.answer.mode)}
                              </span>
                              <SafeMarkdownContent content={parsed.answer.raw_text} />
                              {parsed.answer.citations.length > 0 && (
                                <div className="sn-journal-status">
                                  引用：
                                  {parsed.answer.citations
                                    .map(
                                      (c) =>
                                        `${c.citation_id} ${c.filename} (${formatCitationLocator(c.locator)})`,
                                    )
                                    .join("；")}
                                </div>
                              )}
                            </div>
                          ) : (
                            <div className="sn-journal-answer-v2">
                              <span className="sn-journal-msg-badge">
                                {getTurnModeLabel(parsed.answer.mode)}
                              </span>
                              {parsed.answer.parts.map((part, idx) => (
                                <div key={idx} className="sn-journal-answer-part">
                                  <SafeMarkdownContent content={part.markdown} />
                                </div>
                              ))}
                              {parsed.answer.citations.length > 0 && (
                                <div className="sn-journal-status">
                                  引用：
                                  {parsed.answer.citations
                                    .map(
                                      (c) =>
                                        `${c.citation_id} ${c.filename} (${formatCitationLocator(c.locator)})`,
                                    )
                                    .join("；")}
                                </div>
                              )}
                            </div>
                          )
                        ) : (
                          <div className="sn-journal-message-text">
                            {parsed.kind === "v1" ? parsed.text : ""}
                          </div>
                        )}
                      </li>
                    )
                  })}
                </ol>
              )}
            </div>
          </>
        ) : effective.loadingList ? (
          <div className="sn-journal-empty" role="status">
            <p>正在加载会话…</p>
          </div>
        ) : effective.listError ? (
          <div className="sn-journal-empty">
            <div className="sn-journal-alert" role="alert">
              <span>{effective.listError}</span>
              <button
                type="button"
                className="sn-journal-btn"
                onClick={() => setListAttempt((count) => count + 1)}
              >
                重试
              </button>
            </div>
          </div>
        ) : (
          <div className="sn-journal-empty">
            <p>暂无会话</p>
          </div>
        )}
      </div>
    </section>
  )
}
