import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, test, vi } from "vitest"
import {
  buildCitationLocatorKey,
  formatCitationLocator,
  getProviderLabel,
  startConversationTurn,
} from "../journal/api"
import { parseHistoryMessageContent } from "../journal/turnStream"
import { formatLocatorLabel, isIndexableSourceKind } from "../sources/formatters"
import { sourcesUrl } from "../sources/sourcesApi"
import { StudioPanel } from "../studio/StudioPanel"
import { Button, Badge, Card } from "../../components/ui"
import { ModelCapabilityBadges } from "./ModelCapabilityBadges"
import { ParserRetrievalSettingsPanel } from "./ParserRetrievalSettingsPanel"
import { ProviderBrandIcon } from "./ProviderBrandIcon"
import { ProvidersSettingsPanel } from "./ProvidersSettingsPanel"
import { getModelOutputKind, isTextChatModel, type ProviderModelEntry } from "./providerHubApi"

describe("V2-1 frontend contracts and settings panels", () => {
  test("supports image and spreadsheet locators, indexable kinds, and hub provider label", () => {
    expect(isIndexableSourceKind("image")).toBe(true)
    expect(isIndexableSourceKind("spreadsheet")).toBe(true)
    expect(getProviderLabel("hub")).toBe("模型厂商")

    const sheetLoc = {
      kind: "spreadsheet" as const,
      sheet: "利润表",
      sheet_index: 1,
      row_start: 2,
      row_end: 10,
      col_start: 1,
      col_end: 5,
    }
    expect(formatCitationLocator(sheetLoc)).toBe("工作表「利润表」第 2–10 行")
    expect(formatLocatorLabel(sheetLoc)).toBe("工作表「利润表」第 2–10 行")
    expect(
      buildCitationLocatorKey({
        source_id: "s-1",
        source_version: 1,
        locator: sheetLoc,
      }),
    ).toBe("s-1:v1:sheet:利润表:2-10")

    const imgLoc = { kind: "image" as const, label: "截图_题1.png", parser_id: "vision_slot" }
    expect(formatCitationLocator(imgLoc)).toBe("图片 · 截图_题1.png")
    expect(formatLocatorLabel(imgLoc)).toBe("图片 · 截图_题1.png")
    expect(
      buildCitationLocatorKey({
        source_id: "s-2",
        source_version: 2,
        locator: imgLoc,
      }),
    ).toBe("s-2:v2:image:截图_题1.png")
  })

  test("builds supplementary quick-ingest upload URL with dedupe_reuse flag", () => {
    expect(
      sourcesUrl("nb-1", null, { folderKind: "supplementary", dedupeReuse: true }),
    ).toBe("/api/v1/notebooks/nb-1/sources?folder_kind=supplementary&dedupe_reuse=1")
    expect(sourcesUrl("nb-1", "fld-9")).toBe("/api/v1/notebooks/nb-1/sources?folder_id=fld-9")
  })

  test("deserializes offline and Hub citations and the PageIndex retrieval badge", () => {
    const sheet = { kind: "spreadsheet", sheet: "数据", sheet_index: 0, row_start: 2, row_end: 3 }
    const image = { kind: "image", label: "截图.png", parser_id: "image_meta" }
    const citations = [sheet, image].map((locator, index) => ({
      citation_id: `S${index + 1}`,
      source_id: `source-${index}`,
      source_version: 1,
      index_version: 1,
      filename: index === 0 ? "表格.csv" : "截图.png",
      locator,
      excerpt: "课程证据",
      origin: "course",
    }))
    const part = { origin: "course", markdown: "课程证据", citation_ids: ["S1", "S2"] }
    const offline = parseHistoryMessageContent({
      schema_version: 2, mode: "sources_only", provider: "offline", parts: [part], citations,
    })
    expect(offline).toMatchObject({ kind: "v2", answer: { citations } })
    const hub = parseHistoryMessageContent({
      schema_version: 3, mode: "sources_only", provider: "hub", retrieval_mode: "pageindex",
      blocks: [{ kind: "markdown", basis: "course_excerpt", ...part }],
      citations,
    })
    expect(hub).toMatchObject({
      kind: "v3", answer: { provider: "hub", retrieval_mode: "pageindex", citations },
    })
  })

  test("sends the selected provider and retrieval strategy with the turn", async () => {
    const runId = "v2-audit"
    const fetch = vi.fn<typeof globalThis.fetch>().mockResolvedValue(
      new Response(`event: cancelled\ndata: {"run_id":"${runId}"}\n\n`, {
        headers: { "Content-Type": "text/event-stream" },
      }),
    )
    vi.stubGlobal("fetch", fetch)
    try {
      await startConversationTurn({
        notebookId: "nb",
        conversationId: "chat",
        input: {
          run_id: runId, question: "定位章节", mode: "sources_only", selected_source_ids: ["s"],
          provider: "hub", provider_id: "provider-b", retrieval_strategy: "pageindex",
        },
        signal: new AbortController().signal,
        onEvent: vi.fn(),
      })
      expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toMatchObject({
        provider: "hub", provider_id: "provider-b", retrieval_strategy: "pageindex",
      })
    } finally {
      vi.unstubAllGlobals()
    }
  })

  test("renders ProvidersSettingsPanel and ParserRetrievalSettingsPanel safely in SSR", () => {
    const provHtml = renderToStaticMarkup(createElement(ProvidersSettingsPanel))
    expect(provHtml).toContain("正在加载模型与厂商注册表")
    const parserHtml = renderToStaticMarkup(createElement(ParserRetrievalSettingsPanel))
    expect(parserHtml).toContain("正在读取文档解析器与检索状态")
  })

  test("renders brand SVG icons for mainstream providers, Coding Plans, and local CLIs", () => {
    for (const presetId of [
      "agy_cli",
      "claude_cli",
      "gemini_cli",
      "codex_cli",
      "qwen_cli",
      "kimi_cli",
      "opencode_cli",
      "claude_coding",
      "antigravity_coding",
      "grok_coding",
      "zhipu_coding",
      "qwen_coding",
      "volcengine_coding",
      "kimi_coding",
      "minimax_coding",
      "openai",
      "gemini",
      "deepseek",
      "ollama",
      "codex_siwc",
      "offline",
    ]) {
      const html = renderToStaticMarkup(createElement(ProviderBrandIcon, { presetId }))
      expect(
        html.includes("<svg") || html.includes("image/svg+xml") || html.includes(".svg"),
      ).toBe(true)
      expect(html).toContain("sn-provider-brand-icon")
    }
  })

  test("preserves suggested_followup in v2 and v3 messages", () => {
    const v2 = parseHistoryMessageContent({
      schema_version: 2,
      mode: "free",
      provider: "offline",
      parts: [{ origin: "demo", markdown: "演示回答", citation_ids: [] }],
      citations: [],
      suggested_followup: "能否举一个生活中的反例？",
    })
    expect(v2).toMatchObject({
      kind: "v2",
      answer: { suggested_followup: "能否举一个生活中的反例？" },
    })

    const v3 = parseHistoryMessageContent({
      schema_version: 3,
      mode: "free",
      provider: "hub",
      blocks: [{ kind: "markdown", origin: "general", markdown: "回答", citation_ids: [] }],
      citations: [],
      suggested_followup: "继续推导均衡条件？",
    })
    expect(v3).toMatchObject({
      kind: "v3",
      answer: { suggested_followup: "继续推导均衡条件？" },
    })
  })

  test("renders Forge Plan B index-card panel and shadcn/ui primitives safely in SSR", () => {
    const forgeHtml = renderToStaticMarkup(
      createElement(StudioPanel, {
        notebookId: "nb-1",
        notebookArchived: false,
        loading: false,
        items: [
          {
            id: "course-overview",
            notebookId: "nb-1",
            kind: "course-overview",
            title: "课程概览",
            subtitle: "进行中",
            iconKind: "course-overview",
          },
        ],
        openItemIds: new Set<string>(),
        activeItemId: null,
        onOpenItem: vi.fn(),
      }),
    )
    expect(forgeHtml).toContain("Forge 内容列表")
    expect(forgeHtml).toContain("新建学习内容")
    expect(forgeHtml).toContain("学习成果")
    expect(forgeHtml).toContain("sn-forge-index-card")
    expect(renderToStaticMarkup(createElement(Button, { variant: "default" }, "锻造"))).toContain("锻造")
    expect(renderToStaticMarkup(createElement(Badge, { variant: "accent" }, "12"))).toContain("12")
    expect(renderToStaticMarkup(createElement(Card, null, "纸页"))).toContain("纸页")
  })

  test("filters non-text-output and disabled models cleanly and renders vendor icons & capability badges", () => {
    const base = {
      context_window: 128000,
      supports_vision: false,
      supports_reasoning: false,
      reasoning_efforts: [] as string[],
      supports_structured_outputs: false,
      supports_tools: true,
      supports_web_search: false,
      is_free: false,
      slots: ["chat" as const],
    }
    const textMultimodal: ProviderModelEntry = {
      ...base,
      id: "google/gemini-3.5-flash",
      display_name: "Gemini 3.5 Flash",
      enabled: true,
      vendor: "google",
      input_modalities: ["text", "image", "audio", "pdf"],
      output_modalities: ["text"],
      supports_vision: true,
      supports_reasoning: true,
    }
    const pureImage: ProviderModelEntry = {
      ...base,
      id: "google/nano-banana-2",
      display_name: "Nano Banana 2",
      enabled: true,
      vendor: "google",
      input_modalities: ["text", "image"],
      output_modalities: ["image"],
      supports_vision: true,
      slots: ["image_gen"],
    }
    const pureAudio: ProviderModelEntry = {
      ...base,
      id: "google/lyria-3-pro",
      display_name: "Lyria 3 Pro",
      enabled: true,
      vendor: "google",
      input_modalities: ["text"],
      output_modalities: ["audio"],
      slots: ["tts"],
    }
    const disabledText: ProviderModelEntry = {
      ...textMultimodal,
      id: "deepseek/deepseek-v4.1-flash",
      display_name: "DeepSeek V4.1 Flash",
      enabled: false,
      vendor: "deepseek",
    }

    expect(isTextChatModel(textMultimodal)).toBe(true)
    expect(getModelOutputKind(textMultimodal)).toBe("text")
    expect(isTextChatModel(pureImage)).toBe(false)
    expect(getModelOutputKind(pureImage)).toBe("image")
    expect(isTextChatModel(pureAudio)).toBe(false)
    expect(getModelOutputKind(pureAudio)).toBe("audio")
    expect(isTextChatModel(disabledText)).toBe(false)

    // Real model vendor icon resolution for aggregator model IDs
    for (const modelId of [
      "deepseek/deepseek-v4.1-flash",
      "google/gemini-3.5-flash",
      "anthropic/claude-sonnet-4",
      "qwen/qwen3-max",
      "openai/gpt-5",
    ]) {
      const iconHtml = renderToStaticMarkup(
        createElement(ProviderBrandIcon, { presetId: "openrouter", modelId }),
      )
      expect(iconHtml).toContain("sn-provider-brand-icon")
    }

    // Output modality badges explicitly distinguish multimodal-in->text-out vs image/audio output
    const mmHtml = renderToStaticMarkup(
      createElement(ModelCapabilityBadges, { model: textMultimodal }),
    )
    expect(mmHtml).toContain("多模态→文")
    const imgHtml = renderToStaticMarkup(
      createElement(ModelCapabilityBadges, { model: pureImage }),
    )
    expect(imgHtml).toContain("仅出图")
    const audHtml = renderToStaticMarkup(
      createElement(ModelCapabilityBadges, { model: pureAudio }),
    )
    expect(audHtml).toContain("音频输出")

    // Web search native vs optional tooltip semantics
    const nativeWebHtml = renderToStaticMarkup(
      createElement(ModelCapabilityBadges, {
        model: { ...textMultimodal, supports_web_search: true, web_search_mode: "native" },
      }),
    )
    expect(nativeWebHtml).toContain("原生联网模型")
    const optWebHtml = renderToStaticMarkup(
      createElement(ModelCapabilityBadges, {
        model: { ...textMultimodal, supports_web_search: true, web_search_mode: "optional" },
      }),
    )
    expect(optWebHtml).toContain("默认不搜索网页")
    expect(optWebHtml).toContain("按轮开启联网搜索")
    expect(optWebHtml).toContain("提问仍会发给所选模型")
    expect(optWebHtml).not.toContain("按需开启联网工具")
  })
})
