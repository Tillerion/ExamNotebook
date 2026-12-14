import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { WebToggle, WebReferences, parseWebCitations, safeWebUrl, searchChoice } from "./WebSearch"
import { parseHistoryMessageContent } from "./turnStream"
import type { ProviderConfig, ProviderModelEntry, SearchConfig } from "../settings/providerHubApi"

const hub = { name: "本机替身", protocol: "openai_compat", recipient_revision: "A" } as ProviderConfig
const model = { id: "fixture", web_search_mode: "optional" } as ProviderModelEntry
const service = { preset: "searxng", endpoint: "http://localhost/search", revision: "V" } as SearchConfig
const ref = { citation_id: "W1", title: "<b>合成</b>", snippet: "<script>", domain: "a.test", url: "https://a.test/" }

describe("按轮联网", () => {
  it("仅限资料始终禁用，原生联网明确提醒", () => {
    const choice = searchChoice("sources_only", "hub", hub, { ...model, web_search_mode: "native" }, null, service)
    expect(choice.target).toBeNull()
    const html = renderToStaticMarkup(createElement(WebToggle, { choice, checked: false, busy: false, onChange() {} }))
    expect(html).toContain("disabled")
    expect(html).toContain("原生联网，无法关闭")
    expect(html).toContain("仅限资料时不可联网")
  })
  it("独立端点优先，发送告知仅当前问题及具体接收方，配置变化使旧授权失效", () => {
    const first = searchChoice("mixed", "hub", hub, model, null, service)
    expect(first.target).toBe("V:A:fixture")
    expect(first.notice).toContain(service.endpoint)
    expect(first.notice).toContain("本轮问题")
    expect(first.notice).toContain(hub.name)
    expect(searchChoice("mixed", "hub", hub, model, null).target).toBe("optional:A:fixture")
    expect(searchChoice("mixed", "hub", { ...hub, recipient_revision: "B" }, model, null, service).target)
      .not.toEqual(first.target)
    expect(searchChoice("mixed", "hub", hub, model, null, { ...service, invalid: true }).target).toBeNull()
    expect(searchChoice("free", "responses", null, null, null).reason).toContain("设置")
  })
  it("标题和摘要只作文本，拒绝伪域名和非网页链接，旧消息继续解析", () => {
    for (const link of ["file:///etc", "javascript:alert(1)", "data:text/html", "https://user@a.test", "//a.test"]) {
      expect(safeWebUrl(link)).toBeNull()
    }
    expect(parseWebCitations([ref, { ...ref, domain: "x.test" }, { ...ref, citation_id: "S1" }])).toEqual([ref])
    const html = renderToStaticMarkup(createElement(WebReferences, { items: [ref] }))
    expect(html).toContain("noopener noreferrer")
    expect(html).toContain("&lt;script&gt;")
    expect(html).not.toContain("<b>")
    const msg = { schema_version: 4, mode: "mixed", provider: "hub", raw_text: "回答", citations: [] }
    for (const data of [msg, { ...msg, web_citations: [ref] }]) {
      const parsed = parseHistoryMessageContent(data)
      expect(parsed.kind).toBe("v4")
      if (parsed.kind === "v4") {
        expect(parsed.answer.citations).toEqual([])
        expect(parsed.answer.web_citations).toEqual("web_citations" in data ? [ref] : undefined)
      }
    }
  })
})
