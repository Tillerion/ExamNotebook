import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { afterEach, describe, expect, test, vi } from "vitest"
import {
  buildCitationLocatorKey,
  cancelConversationTurn,
  formatCitationLocator,
  getKnowledgeProviderCapability,
  mergeHistoryMessages,
  startConversationTurn,
  unicodeLength,
  validateQuestionText,
} from "./api"
import { ConversationThreadView } from "./ConversationThreadView"
import {
  consumeTurnSseStream,
  extractOfflineLiteralExcerpt,
  parseHistoryMessageContent,
  runTurnWithReconnect,
  TurnTransportError,
} from "./turnStream"
import type {
  AnswerContentV2,
  HistoryMessage,
  TurnInput,
  TurnStreamEvent,
} from "./types"

function makeSseResponse(
  chunks: string[],
  headers: Record<string, string> = { "Content-Type": "text/event-stream" },
  status = 200,
): Response {
  const encoder = new TextEncoder()
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk))
      }
      controller.close()
    },
  })
  return new Response(stream, { status, headers })
}

function makeByteChunksResponse(
  chunks: Uint8Array[],
  headers: Record<string, string> = { "Content-Type": "text/event-stream" },
): Response {
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(chunk)
      }
      controller.close()
    },
  })
  return new Response(stream, { status: 200, headers })
}

function makeSampleTurnMessages(
  convId: string,
  posStart = 1,
): [HistoryMessage, HistoryMessage] {
  const answer: AnswerContentV2 = {
    schema_version: 2,
    mode: "sources_only",
    provider: "offline",
    parts: [
      {
        origin: "course",
        markdown: "使用 `fillna` 进行缺失值填补。",
        citation_ids: ["S1"],
      },
    ],
    citations: [
      {
        citation_id: "S1",
        source_id: "src-1",
        source_version: 1,
        index_version: 1,
        filename: "数据清洗.pdf",
        locator: { kind: "pdf", page: 1 },
        excerpt: "使用 fillna() 填补缺失值。",
        origin: "course",
      },
    ],
  }
  return [
    {
      id: `u-${posStart}`,
      conversation_id: convId,
      position: posStart,
      role: "user",
      content_json: { text: "缺失值填补用什么函数" },
      created_at: "2026-11-25T10:00:00Z",
      status: "complete",
    },
    {
      id: `a-${posStart + 1}`,
      conversation_id: convId,
      position: posStart + 1,
      role: "assistant",
      content_json: answer,
      created_at: "2026-11-25T10:00:02Z",
      status: "complete",
    },
  ]
}

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe("SSE stream parser resilience", () => {
  test("parses split frames, CRLF, split CRLF across chunks, multi-byte UTF-8, comments, and ignores stale run_id", async () => {
    const runId = "11111111-1111-4111-8111-111111111111"
    const staleRunId = "99999999-9999-4999-8999-999999999999"
    const [uMsg, aMsg] = makeSampleTurnMessages("conv-1")

    const raw = [
      `: keepalive\r\n\r\n`,
      `event: status\r\n`,
      `data: {"run_id":"${staleRunId}","stage":"answering"}\r\n\r\n`,
      `event: status\r\n`,
      `data: {"run_id":"${runId}","stage":"retrieving"}\r\n\r\n`,
      `event:status\r\n`,
      `data:{"run_id":"${runId}","stage":"answering"}\r\n\r\n`,
      `event: completed\r\n`,
      `data: ${JSON.stringify({ run_id: runId, messages: [uMsg, aMsg] })}\r\n\r\n`,
      `event: error\r\n`,
      `data: {"run_id":"${runId}","code":"late","message":"should ignore","retryable":true}\r\n\r\n`,
    ].join("")

    // Slice into arbitrary 5-byte chunks so UTF-8 Chinese characters AND \r\n boundaries split across chunks
    const allBytes = new TextEncoder().encode(raw)
    const byteChunks: Uint8Array[] = []
    for (let i = 0; i < allBytes.length; i += 5) {
      byteChunks.push(allBytes.slice(i, i + 5))
    }

    const received: TurnStreamEvent[] = []
    const result = await consumeTurnSseStream(
      makeByteChunksResponse(byteChunks),
      {
        expectedRunId: runId,
        onEvent: (evt) => received.push(evt),
      },
    )

    expect(result).toBe("terminal")
    expect(received.map((e) => e.event)).toEqual([
      "status",
      "status",
      "completed",
    ])
    expect(received[0]).toEqual({
      event: "status",
      data: { run_id: runId, stage: "retrieving" },
    })
    expect(received[1]).toEqual({
      event: "status",
      data: { run_id: runId, stage: "answering" },
    })
    expect(received[2]?.event).toBe("completed")
  })

  test("handles LF, CR, multi-line data, and trailing EOF frame without blank line", async () => {
    const runId = "22222222-2222-4222-8222-222222222222"
    const line1 = `{"run_id":`
    const line2 = `"${runId}"}`

    const received: TurnStreamEvent[] = []
    const result = await consumeTurnSseStream(
      makeSseResponse([
        `event: status\rdata: {"run_id":"${runId}","stage":"saving"}\r\r`,
        `event: cancelled\ndata: ${line1}\ndata: ${line2}`,
      ]),
      {
        expectedRunId: runId,
        onEvent: (evt) => received.push(evt),
      },
    )

    expect(result).toBe("terminal")
    expect(received).toEqual([
      { event: "status", data: { run_id: runId, stage: "saving" } },
      { event: "cancelled", data: { run_id: runId } },
    ])
  })

  test("rejects wrong Content-Type and malformed JSON frames, and detects incomplete streams", async () => {
    const runId = "33333333-3333-4333-8333-333333333333"

    await expect(
      consumeTurnSseStream(
        new Response(JSON.stringify({ ok: false }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
        { expectedRunId: runId, onEvent: () => {} },
      ),
    ).rejects.toBeInstanceOf(TurnTransportError)

    await expect(
      consumeTurnSseStream(
        makeSseResponse([`event: status\ndata: {broken-json\n\n`]),
        { expectedRunId: runId, onEvent: () => {} },
      ),
    ).rejects.toMatchObject({ code: "invalid_transport" })

    const incompleteEvents: TurnStreamEvent[] = []
    const outcome = await consumeTurnSseStream(
      makeSseResponse([
        `event: status\ndata: {"run_id":"${runId}","stage":"retrieving"}\n\n`,
      ]),
      {
        expectedRunId: runId,
        onEvent: (evt) => incompleteEvents.push(evt),
      },
    )
    expect(outcome).toBe("incomplete")
    expect(incompleteEvents).toHaveLength(1)
  })
})

describe("turn reconnect, cancel, validation, and message compatibility", () => {
  test("reconnects exactly once with identical run_id and payload on ambiguous drop, and handles turn_busy", async () => {
    const runId = "44444444-4444-4444-8444-444444444444"
    const input: TurnInput = {
      run_id: runId,
      question: "解释均衡价格",
      mode: "sources_only",
      selected_source_ids: ["src-1"],
    }
    const [uMsg, aMsg] = makeSampleTurnMessages("conv-1")

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeSseResponse([
          `event: status\ndata: {"run_id":"${runId}","stage":"retrieving"}\n\n`,
        ]),
      )
      .mockResolvedValueOnce(
        makeSseResponse([
          `event: completed\ndata: ${JSON.stringify({ run_id: runId, messages: [uMsg, aMsg] })}\n\n`,
        ]),
      )
    vi.stubGlobal("fetch", fetchMock)

    const events: TurnStreamEvent[] = []
    const onReconnecting = vi.fn()
    const res = await runTurnWithReconnect({
      notebookId: "nb-1",
      conversationId: "conv-1",
      input,
      signal: new AbortController().signal,
      parseHttpError: async (r) =>
        Object.assign(new Error("err"), { status: r.status, code: "err" }),
      onEvent: (e) => events.push(e),
      onReconnecting,
      turnsPath: "/api/v1/notebooks/nb-1/conversations/conv-1/turns",
    })

    expect(res.outcome).toBe("terminal")
    expect(onReconnecting).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(fetchMock.mock.calls[0]?.[1]?.body).toBe(JSON.stringify(input))
    expect(fetchMock.mock.calls[1]?.[1]?.body).toBe(JSON.stringify(input))
    expect(events.map((e) => e.event)).toEqual(["status", "completed"])

    // Case 2: reconnect returns 409 turn_busy -> still_running
    const busyMock = vi
      .fn<typeof fetch>()
      .mockRejectedValueOnce(new TypeError("network reset"))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ detail: { code: "turn_busy", message: "正在运行" } }),
          { status: 409, headers: { "Content-Type": "application/json" } },
        ),
      )
    vi.stubGlobal("fetch", busyMock)

    const busyRes = await runTurnWithReconnect({
      notebookId: "nb-1",
      conversationId: "conv-1",
      input,
      signal: new AbortController().signal,
      parseHttpError: async (r) =>
        Object.assign(new Error("正在运行"), {
          status: r.status,
          code: "turn_busy",
        }),
      onEvent: () => {},
      turnsPath: "/api/v1/notebooks/nb-1/conversations/conv-1/turns",
    })
    expect(busyRes.outcome).toBe("still_running")
    expect(busyMock).toHaveBeenCalledTimes(2)
  })

  test("does NOT auto-reconnect on definitive 4xx/5xx or invalid_transport responses", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: { code: "source_not_ready", message: "所选资料未完成索引" },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      ),
    )
    vi.stubGlobal("fetch", fetchMock)

    await expect(
      runTurnWithReconnect({
        notebookId: "nb-1",
        conversationId: "conv-1",
        input: {
          run_id: "55555555-5555-4555-8555-555555555555",
          question: "test",
          mode: "sources_only",
          selected_source_ids: ["src-1"],
        },
        signal: new AbortController().signal,
        parseHttpError: async (r) =>
          Object.assign(new Error("所选资料未完成索引"), {
            status: r.status,
            code: "source_not_ready",
          }),
        onEvent: () => {},
        turnsPath: "/api/v1/notebooks/nb-1/conversations/conv-1/turns",
      }),
    ).rejects.toMatchObject({ status: 409, code: "source_not_ready" })
    expect(fetchMock).toHaveBeenCalledTimes(1)

    const badTransportMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(JSON.stringify({ unexpected: true }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    )
    vi.stubGlobal("fetch", badTransportMock)

    await expect(
      runTurnWithReconnect({
        notebookId: "nb-1",
        conversationId: "conv-1",
        input: {
          run_id: "55555555-5555-4555-8555-555555555556",
          question: "test",
          mode: "sources_only",
          selected_source_ids: ["src-1"],
        },
        signal: new AbortController().signal,
        parseHttpError: async (r) =>
          Object.assign(new Error("err"), { status: r.status, code: "err" }),
        onEvent: () => {},
        turnsPath: "/api/v1/notebooks/nb-1/conversations/conv-1/turns",
      }),
    ).rejects.toMatchObject({ code: "invalid_transport" })
    expect(badTransportMock).toHaveBeenCalledTimes(1)
  })

  test("cancelConversationTurn calls cancel endpoint with workspace header", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          run_id: "66666666-6666-4666-8666-666666666666",
          state: "cancelled",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    )
    vi.stubGlobal("fetch", fetchMock)

    const out = await cancelConversationTurn(
      "nb-1",
      "conv-1",
      "66666666-6666-4666-8666-666666666666",
    )
    expect(out).toEqual({
      run_id: "66666666-6666-4666-8666-666666666666",
      state: "cancelled",
    })
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/notebooks/nb-1/conversations/conv-1/turns/66666666-6666-4666-8666-666666666666/cancel",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "X-ExamNotebook-Action": "workspace",
        }),
      }),
    )
  })

  test("validates Unicode question length, merges messages without duplicates, and parses V1/V2 content", () => {
    expect(unicodeLength("😀")).toBe(1)
    expect(validateQuestionText("   ").ok).toBe(false)
    expect(validateQuestionText("a\u0000b").ok).toBe(false)
    expect(validateQuestionText("😀".repeat(2000)).ok).toBe(true)
    expect(validateQuestionText("😀".repeat(2001)).ok).toBe(false)

    expect(parseHistoryMessageContent({ text: "旧版回复" })).toEqual({
      kind: "v1",
      text: "旧版回复",
    })

    const [uMsg, aMsg] = makeSampleTurnMessages("conv-1", 3)
    const parsedV2 = parseHistoryMessageContent(aMsg.content_json)
    expect(parsedV2.kind).toBe("v2")
    if (parsedV2.kind === "v2") {
      expect(parsedV2.answer.citations[0]?.filename).toBe("数据清洗.pdf")
    }

    expect(
      formatCitationLocator({ kind: "text", line_start: 3, line_end: 4 }),
    ).toBe("第 3–4 行")
    expect(
      buildCitationLocatorKey({
        source_id: "src-1",
        source_version: 2,
        locator: { kind: "pdf", page: 3 },
      }),
    ).toBe("src-1:v2:pdf:3")

    expect(
      formatCitationLocator({
        kind: "slide",
        slide: 2,
        object_kind: "chart",
        object_label: "季度营收",
      }),
    ).toBe("第 2 页幻灯片 · 图表")
    expect(
      formatCitationLocator({
        kind: "docx",
        block_index: 3,
        object_kind: "image",
        asset_id: "docx_b3_i1_1234567890ab",
      }),
    ).toBe("文档第 3 处 · 图片")
    expect(
      buildCitationLocatorKey({
        source_id: "src-ppt",
        source_version: 1,
        locator: {
          kind: "slide",
          slide: 3,
          object_kind: "image",
          asset_id: "ppt_s3_i1_abcdef123456",
        },
      }),
    ).toBe("src-ppt:v1:slide:3:image:ppt_s3_i1_abcdef123456")

    const parsedMultimodal = parseHistoryMessageContent({
      schema_version: 2,
      mode: "sources_only",
      provider: "offline",
      parts: [{ origin: "course", markdown: "证据", citation_ids: ["S1", "S2"] }],
      citations: [
        {
          citation_id: "S1",
          source_id: "src-ppt",
          source_version: 1,
          index_version: 1,
          filename: "课件.pptx",
          locator: {
            kind: "slide",
            slide: 2,
            object_kind: "chart",
            object_label: "季度营收",
            asset_id: null,
          },
          excerpt: "[原生图表] 季度营收",
          origin: "course",
        },
        {
          citation_id: "S2",
          source_id: "src-docx",
          source_version: 1,
          index_version: 1,
          filename: "报告.docx",
          locator: {
            kind: "docx",
            block_index: 4,
            object_kind: "image",
            object_label: "图 1",
            asset_id: "docx_b4_i1_abcdef123456",
          },
          excerpt: "[内嵌图片] 图 1",
          origin: "course",
        },
      ],
    })
    expect(parsedMultimodal.kind).toBe("v2")
    if (parsedMultimodal.kind === "v2") {
      expect(parsedMultimodal.answer.citations).toHaveLength(2)
      expect(parsedMultimodal.answer.citations[0]?.locator).toEqual({
        kind: "slide",
        slide: 2,
        object_kind: "chart",
        object_label: "季度营收",
        asset_id: null,
      })
      expect(parsedMultimodal.answer.citations[1]?.locator).toEqual({
        kind: "docx",
        block_index: 4,
        object_kind: "image",
        object_label: "图 1",
        asset_id: "docx_b4_i1_abcdef123456",
      })
    }

    const merged = mergeHistoryMessages(
      [uMsg, aMsg],
      [
        aMsg,
        { ...uMsg, id: "foreign", conversation_id: "conv-other" },
      ],
      "conv-1",
    )
    expect(merged.map((m) => m.id)).toEqual(["u-3", "a-4"])
  })

  test("ConversationThreadView SSR renders default sources_only mode, pending model selection, and compact composer controls", () => {
    const html = renderToStaticMarkup(
      createElement(ConversationThreadView, {
        notebookId: "nb-1",
        conversationId: "conv-1",
        conversationTitle: "测试会话",
      }),
    )
    expect(html).toContain("选择资料")
    expect(html).toContain("工具")
    expect(html).toContain("仅限资料")
    // The browser only knows there are no models once the catalog has loaded.
    // workspace-live-chat.spec.ts checks that second state against an empty workspace.
    expect(html).toContain('class="sn-composer-model-label">正在读取模型…</span>')
    expect(html).not.toContain("未配置模型")
    expect(html).toContain('title="切换模型厂商或订阅回答，选择模型与推理强度"')
    expect(html).not.toContain("离线演示")
    expect(html).toContain("回答通道与模型设置")
    expect(html).toContain("上下文")
    expect(html).toContain("发送")
  })

  test("getKnowledgeProviderCapability and startConversationTurn forward optional provider cleanly", async () => {
    const runId = "77777777-7777-4777-8777-777777777777"
    const [uMsg, aMsg] = makeSampleTurnMessages("conv-1")
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            default_provider: "offline",
            responses_available: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        makeSseResponse([
          `event: completed\ndata: ${JSON.stringify({ run_id: runId, messages: [uMsg, aMsg] })}\n\n`,
        ]),
      )
    vi.stubGlobal("fetch", fetchMock)

    const cap = await getKnowledgeProviderCapability()
    expect(cap).toEqual({
      default_provider: "offline",
      responses_available: true,
    })
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/v1/knowledge/provider",
      expect.objectContaining({ method: "GET", cache: "no-store" }),
    )

    await startConversationTurn({
      notebookId: "nb-1",
      conversationId: "conv-1",
      input: {
        run_id: runId,
        question: "解释均衡价格",
        mode: "free",
        selected_source_ids: ["should-be-cleared"],
        provider: "responses",
      },
      signal: new AbortController().signal,
      onEvent: () => {},
    })
    expect(fetchMock.mock.calls[1]?.[1]?.body).toBe(
      JSON.stringify({
        run_id: runId,
        question: "解释均衡价格",
        mode: "free",
        selected_source_ids: [],
        provider: "responses",
      }),
    )
  })

  test("startConversationTurn forwards visual_review only when explicitly true", async () => {
    const runId1 = "88888888-8888-4888-8888-888888888881"
    const runId2 = "88888888-8888-4888-8888-888888888882"
    const [uMsg, aMsg] = makeSampleTurnMessages("conv-1")
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            default_provider: "offline",
            responses_available: true,
            visual_review_available: true,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        makeSseResponse([
          `event: completed\ndata: ${JSON.stringify({ run_id: runId1, messages: [uMsg, aMsg] })}\n\n`,
        ]),
      )
      .mockResolvedValueOnce(
        makeSseResponse([
          `event: completed\ndata: ${JSON.stringify({ run_id: runId2, messages: [uMsg, aMsg] })}\n\n`,
        ]),
      )
    vi.stubGlobal("fetch", fetchMock)

    const cap = await getKnowledgeProviderCapability()
    expect(cap.visual_review_available).toBe(true)

    await startConversationTurn({
      notebookId: "nb-1",
      conversationId: "conv-1",
      input: {
        run_id: runId1,
        question: "看图分析趋势",
        mode: "sources_only",
        selected_source_ids: ["src-1"],
        provider: "responses",
        visual_review: true,
      },
      signal: new AbortController().signal,
      onEvent: () => {},
    })
    expect(fetchMock.mock.calls[1]?.[1]?.body).toBe(
      JSON.stringify({
        run_id: runId1,
        question: "看图分析趋势",
        mode: "sources_only",
        selected_source_ids: ["src-1"],
        provider: "responses",
        visual_review: true,
      }),
    )

    await startConversationTurn({
      notebookId: "nb-1",
      conversationId: "conv-1",
      input: {
        run_id: runId2,
        question: "普通文本追问",
        mode: "sources_only",
        selected_source_ids: ["src-1"],
        provider: "responses",
        visual_review: false,
      },
      signal: new AbortController().signal,
      onEvent: () => {},
    })
    expect(fetchMock.mock.calls[2]?.[1]?.body).toBe(
      JSON.stringify({
        run_id: runId2,
        question: "普通文本追问",
        mode: "sources_only",
        selected_source_ids: ["src-1"],
        provider: "responses",
      }),
    )
  })

  test("extractOfflineLiteralExcerpt unwraps only single literal text fences and keeps code blocks intact", () => {
    expect(
      extractOfflineLiteralExcerpt(
        "```text\n第一行正文\n第二行包含 # 井号与 <script>alert(1)</script>\n```",
      ),
    ).toBe("第一行正文\n第二行包含 # 井号与 <script>alert(1)</script>")

    // 4-backtick breakout-proof fence wrapping literal triple-backticks
    expect(
      extractOfflineLiteralExcerpt(
        "````text\n示例片段：\n```python\nprint('hi')\n```\n````",
      ),
    ).toBe("示例片段：\n```python\nprint('hi')\n```")

    // True code blocks, non-text languages, multi-block markdown, or prose must NOT unwrap
    expect(
      extractOfflineLiteralExcerpt("```python\ndf.fillna(0)\n```"),
    ).toBeNull()
    expect(
      extractOfflineLiteralExcerpt("```\nplain fence\n```"),
    ).toBeNull()
    expect(
      extractOfflineLiteralExcerpt("```text\nfirst\n```\n\n```text\nsecond\n```"),
    ).toBeNull()
    expect(
      extractOfflineLiteralExcerpt("前置说明\n\n```text\n摘录\n```"),
    ).toBeNull()
    expect(extractOfflineLiteralExcerpt("普通段落文本")).toBeNull()
  })

  test("consumeTurnSseStream emits incremental delta events and filters stale run_ids", async () => {
    const runId = "11111111-1111-4111-8111-111111111111"
    const staleId = "22222222-2222-4222-8222-222222222222"
    const chunks = [
      `event: status\ndata: {"run_id":"${runId}","stage":"answering"}\n\n`,
      `event: delta\ndata: {"run_id":"${runId}","text":"第一段"}\n\n`,
      `event: delta\ndata: {"run_id":"${staleId}","text":"忽略旧会话"}\n\n`,
      `event: delta\ndata: {"run_id":"${runId}","text":"第二段"}\n\n`,
      `event: cancelled\ndata: {"run_id":"${runId}"}\n\n`,
    ]
    const encoder = new TextEncoder()
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) {
          controller.enqueue(encoder.encode(chunk))
        }
        controller.close()
      },
    })
    const response = new Response(stream, {
      status: 200,
      headers: { "content-type": "text/event-stream" },
    })
    const seen: TurnStreamEvent[] = []
    const outcome = await consumeTurnSseStream(response, {
      expectedRunId: runId,
      onEvent: (evt) => seen.push(evt),
    })
    expect(outcome).toBe("terminal")
    expect(seen).toEqual([
      { event: "status", data: { run_id: runId, stage: "answering" } },
      { event: "delta", data: { run_id: runId, text: "第一段" } },
      { event: "delta", data: { run_id: runId, text: "第二段" } },
      { event: "cancelled", data: { run_id: runId } },
    ])
  })

  test.each([true, false])("removes the retired embedded retry hint from stored truncation (parts=%s)", (withParts) => {
    const answer = "这是需要保留的内容。"
    const retiredHint =
      "> ⚠️ **本轮回复因达到模型最大输出长度上限而被截断**，后半部分可能不完整。你可以点击下方「重试」、发送「请继续接着上面未完的部分」，或在模型参数中调高最大输出上限。"
    const rawText = answer + "\n\n" + retiredHint
    const parsed = parseHistoryMessageContent({
      schema_version: 4,
      mode: "free",
      provider: "hub",
      raw_text: rawText,
      truncated: true,
      parts: withParts ? [{ id: "original", kind: "markdown", content: rawText }] : [],
    })
    expect(parsed.kind).toBe("v4")
    if (parsed.kind !== "v4") throw new Error("Expected a v4 answer")
    expect(parsed.answer.raw_text).toBe(answer)
    expect(parsed.answer.truncated).toBe(true)
    expect(parsed.parts).toEqual([expect.objectContaining({ kind: "markdown", content: answer })])
  })

  test("parseHistoryMessageContent decodes AnswerContentV4 with parts, timing, and turn_intent while keeping v2/v3 compatibility", () => {
    const parsedV4 = parseHistoryMessageContent({
      schema_version: 4,
      mode: "mixed",
      provider: "hub",
      raw_text: "结论：成本为 $100。\n\n```spec\n...\n```",
      parts: [
        { id: "md-0", kind: "markdown", content: "结论：成本为 $100。" },
        {
          id: "spec-1",
          kind: "spec",
          raw: "{}",
          spec: {
            root: "r",
            elements: {
              r: { type: "BoundaryCard", props: { title: "适用条件", premises: ["x > 0"] } },
            },
          },
        },
      ],
      citations: [],
      turn_intent: "diagnose",
      timing: { retrieval_ms: 0, upstream_to_sse_overhead_ms: 3 },
      suggested_followup: "继续看下一个典型例题？",
      failover_notice: "主模型限流，已自动切换至备用模型。",
      vision_relay_notice: "当前主模型不支持看图，已由辅助模型识图转写。",
    })
    expect(parsedV4.kind).toBe("v4")
    if (parsedV4.kind === "v4") {
      expect(parsedV4.answer.turn_intent).toBe("diagnose")
      expect(parsedV4.answer.timing?.upstream_to_sse_overhead_ms).toBe(3)
      expect(parsedV4.parts.map((p) => p.kind)).toEqual(["markdown", "spec"])
      expect(parsedV4.parts[0]?.streaming).toBe(false)
      expect(parsedV4.answer.suggested_followup).toBe("继续看下一个典型例题？")
      expect(parsedV4.answer.failover_notice).toBe("主模型限流，已自动切换至备用模型。")
      expect(parsedV4.answer.vision_relay_notice).toBe("当前主模型不支持看图，已由辅助模型识图转写。")
    }
  })
})
