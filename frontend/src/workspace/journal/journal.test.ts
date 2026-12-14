import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test, vi } from "vitest"
import {
  buildNotePatch,
  createConversation,
  createNote,
  JournalApiError,
  listConversationMessages,
  listConversations,
  listNotes,
  MAX_NOTE_MARKDOWN_BYTES,
  MAX_TITLE_LENGTH,
  sortByUpdatedDesc,
  sortMessagesByPosition,
  updateNote,
  utf8ByteLength,
  validateNoteMarkdown,
  validateOptionalTitle,
  validateTitle,
} from "./api"
import { ConversationsPanel, NotesPanel } from "./index"
import type { Conversation, HistoryMessage, Note } from "./types"

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("journal validation and formatting helpers", () => {
  test("validates required and optional titles according to contract", () => {
    expect(validateTitle("   ")).toEqual({ ok: false, message: "标题不能为空。" })
    expect(validateTitle("  宏观导论  ")).toEqual({ ok: true, value: "宏观导论" })
    expect(validateTitle("a".repeat(MAX_TITLE_LENGTH + 1)).ok).toBe(false)

    expect(validateOptionalTitle("   ")).toEqual({ ok: true, value: undefined })
    expect(validateOptionalTitle("  期中复习  ")).toEqual({
      ok: true,
      value: "期中复习",
    })
    expect(validateOptionalTitle("中".repeat(MAX_TITLE_LENGTH + 1)).ok).toBe(
      false,
    )
  })

  test("enforces 256 KiB UTF-8 byte limit on note markdown", () => {
    const exact = "a".repeat(MAX_NOTE_MARKDOWN_BYTES)
    expect(utf8ByteLength(exact)).toBe(MAX_NOTE_MARKDOWN_BYTES)
    expect(validateNoteMarkdown(exact)).toEqual({ ok: true })
    expect(validateNoteMarkdown(`${exact}a`).ok).toBe(false)

    const multibyteOverflow = "汉".repeat(Math.ceil(MAX_NOTE_MARKDOWN_BYTES / 3) + 1)
    expect(validateNoteMarkdown(multibyteOverflow).ok).toBe(false)
  })

  test("buildNotePatch keeps title and body separate and preserves markdown verbatim", () => {
    const note: Pick<Note, "title" | "markdown"> = {
      title: "供需均衡",
      markdown: "  # 推导\n\n- 第一条  \n",
    }

    // Trimmed-equal title + identical verbatim markdown -> null (never empty PATCH)
    expect(buildNotePatch(note, "  供需均衡  ", "  # 推导\n\n- 第一条  \n")).toBeNull()

    // Only markdown whitespace changed -> PATCH includes only markdown verbatim
    expect(
      buildNotePatch(note, "供需均衡", "  # 推导\n\n- 第一条  \n\n"),
    ).toEqual({
      markdown: "  # 推导\n\n- 第一条  \n\n",
    })

    // Only title changed -> PATCH includes only trimmed title
    expect(
      buildNotePatch(note, "  供需均衡（修订） ", note.markdown),
    ).toEqual({
      title: "供需均衡（修订）",
    })
  })

  test("sorts notes/conversations by updated_at desc with id tie-breaker and messages by position asc", () => {
    const sorted = sortByUpdatedDesc([
      { id: "id-a", updated_at: "2026-11-24T10:00:00Z" },
      { id: "id-b", updated_at: "2026-11-24T10:00:00Z" },
      { id: "id-c", updated_at: "2026-11-24T11:00:00Z" },
    ])
    expect(sorted.map((item) => item.id)).toEqual(["id-c", "id-b", "id-a"])

    const messages: HistoryMessage[] = [
      {
        id: "m-2",
        conversation_id: "c-1",
        position: 2,
        role: "assistant",
        content_json: { text: "均衡价格上升。" },
        created_at: "2026-11-24T10:01:00Z",
        status: "complete",
      },
      {
        id: "m-1",
        conversation_id: "c-1",
        position: 1,
        role: "user",
        content_json: { text: "需求增加会怎样？" },
        created_at: "2026-11-24T10:00:00Z",
        status: "complete",
      },
    ]
    expect(sortMessagesByPosition(messages).map((m) => m.position)).toEqual([1, 2])
  })
})

describe("journal HTTP API client", () => {
  test("calls frozen note endpoints with required workspace headers and verbatim markdown", async () => {
    const sampleNote: Note = {
      id: "note-1",
      notebook_id: "nb-1",
      title: "弹性笔记",
      markdown: "  **重点**\n\n- 保留缩进  \n",
      created_at: "2026-11-24T09:00:00Z",
      updated_at: "2026-11-24T09:00:00Z",
    }

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse([sampleNote], 200))
      .mockResolvedValueOnce(jsonResponse(sampleNote, 201))
      .mockResolvedValueOnce(
        jsonResponse({ ...sampleNote, title: "弹性笔记2" }, 200),
      )
    vi.stubGlobal("fetch", fetchMock)

    const controller = new AbortController()
    const list = await listNotes("nb-1", controller.signal)
    expect(list).toEqual([sampleNote])
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/notebooks/nb-1/notes",
      expect.objectContaining({
        method: "GET",
        cache: "no-store",
        signal: controller.signal,
      }),
    )

    const created = await createNote("nb-1", {
      title: "弹性笔记",
      markdown: "  **重点**\n\n- 保留缩进  \n",
    })
    expect(created.markdown).toBe("  **重点**\n\n- 保留缩进  \n")
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/notebooks/nb-1/notes",
      expect.objectContaining({
        method: "POST",
        headers: {
          "X-ExamNotebook-Action": "workspace",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          title: "弹性笔记",
          markdown: "  **重点**\n\n- 保留缩进  \n",
        }),
      }),
    )

    await updateNote("nb-1", "note-1", { title: "弹性笔记2" })
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/notebooks/nb-1/notes/note-1",
      expect.objectContaining({
        method: "PATCH",
        headers: {
          "X-ExamNotebook-Action": "workspace",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ title: "弹性笔记2" }),
      }),
    )

    await expect(updateNote("nb-1", "note-1", {})).rejects.toMatchObject({
      status: 422,
      code: "empty_patch",
    })
    expect(fetchMock).toHaveBeenCalledTimes(3)
  })

  test("calls frozen conversation and history endpoints and parses structured errors", async () => {
    const conv: Conversation = {
      id: "conv-1",
      notebook_id: "nb-2",
      title: "新会话",
      created_at: "2026-11-24T09:00:00Z",
      updated_at: "2026-11-24T09:00:00Z",
    }
    const history: HistoryMessage[] = [
      {
        id: "msg-1",
        conversation_id: "conv-1",
        position: 1,
        role: "user",
        content_json: { text: "解释边际效用。" },
        created_at: "2026-11-24T09:01:00Z",
        status: "complete",
      },
    ]

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse([], 200))
      .mockResolvedValueOnce(jsonResponse(conv, 201))
      .mockResolvedValueOnce(jsonResponse(history, 200))
      .mockResolvedValueOnce(
        jsonResponse(
          { detail: { code: "not_found", message: "课程已归档或不存在。" } },
          404,
        ),
      )
    vi.stubGlobal("fetch", fetchMock)

    expect(await listConversations("nb-2")).toEqual([])
    expect(await createConversation("nb-2", {})).toEqual(conv)
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/v1/notebooks/nb-2/conversations",
      expect.objectContaining({
        method: "POST",
        headers: {
          "X-ExamNotebook-Action": "workspace",
          "Content-Type": "application/json",
        },
        body: JSON.stringify({}),
      }),
    )

    expect(await listConversationMessages("nb-2", "conv-1")).toEqual(history)
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/v1/notebooks/nb-2/conversations/conv-1/messages",
      expect.objectContaining({
        method: "GET",
        cache: "no-store",
      }),
    )

    await expect(listNotes("nb-archived")).rejects.toEqual(
      new JournalApiError(404, "not_found", "课程已归档或不存在。"),
    )
  })
})

describe("journal panel exports and baseline markup", () => {
  test("exports NotesPanel and ConversationsPanel without AI controls or fake messages", () => {
    const notesHtml = renderToStaticMarkup(
      createElement(NotesPanel, { notebookId: "nb-1" }),
    )
    expect(notesHtml).toContain("sn-notes-panel")
    expect(notesHtml).toContain("新建笔记")
    expect(notesHtml).toContain("正在加载笔记")

    const convHtml = renderToStaticMarkup(
      createElement(ConversationsPanel, { notebookId: "nb-1" }),
    )
    expect(convHtml).toContain("sn-conversations-panel")
    expect(convHtml).toContain("新建会话")
    expect(convHtml).toContain("正在加载会话")
    // Ensure ConversationsPanel has no AI composer textarea or generation controls
    expect(convHtml).not.toContain("<textarea")
    expect(convHtml).not.toContain("发送")
    expect(convHtml).not.toContain("生成")
  })
})
