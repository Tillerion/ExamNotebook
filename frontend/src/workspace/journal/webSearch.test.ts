import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"
import { WebToggle, WebReferences, parseWebCitations, safeWebUrl, searchChoice, webSelection } from "./WebSearch"
import { parseHistoryMessageContent } from "./turnStream"
import type { ProviderConfig, ProviderModelEntry, SearchConfig } from "../settings/providerHubApi"

const hub = { name: "本机替身", protocol: "openai_compat", recipient_revision: "A" } as ProviderConfig
const model = { id: "fixture", web_search_mode: "optional" } as ProviderModelEntry
const service = { preset: "searxng", endpoint: "http://localhost/search", revision: "V" } as SearchConfig
const ref = { citation_id: "W1", title: "<b>合成</b>", snippet: "<script>", domain: "a.test", url: "https://a.test/" }

describe("按轮联网", () => {
  it("仅限资料始终禁用，原生联网明确提醒", () => {
    const choice = searchChoice("sources_only", "hub", hub, { ...model, web_search_mode: "native" }, null, service)
    expect(choice.sources).toHaveLength(0)
    const selection = webSelection(choice, null, "chat")
    const html = renderToStaticMarkup(createElement(WebToggle, {
      choice, selection, busy: false, open: true, onOpen() {}, onChange() {},
    }))
    expect(html).toContain("原生联网，无法关闭")
    expect(html).toContain("仅限资料时不可联网")
    expect(html).not.toContain("sn-web-detail-btn")
    expect(searchChoice("mixed", "hub", hub, { ...model, web_search_mode: "native" }, null, service).sources).toEqual([])
    expect(searchChoice("sources_only", "hub", hub, model, null, service).sources).toEqual([])
  })
  it("授权与设置分离，受限账号无管理入口，原生模型限制不随授权丢失", () => {
    const native = { ...model, web_search_mode: "native" as const }
    const denied = searchChoice("sources_only", "hub", hub, native, null, service, true, false, false)
    expect(denied).toMatchObject({ native: true, configure: false, sources: [] })
    expect(searchChoice("mixed", "hub", hub, model, null, service, true, false, false).sources).toEqual([])
    const strict = searchChoice("mixed","hub",hub,model,null,service,true)
    expect(strict.configure).toBe(false)
    const html = renderToStaticMarkup(createElement(WebToggle, {
      choice:strict, selection:webSelection(strict,null,"chat"), busy:false, singleTurn:true, open:true,
      onOpen(){}, onChange(){}, onConfigure(){},
    }))
    expect(html).toContain("仅本轮")
    expect(html).not.toContain("常驻开启")
    expect(html).not.toContain("前往默认模型")
    expect(searchChoice("mixed","responses",null,null,"test",{...service,invalid:true}).configure).toBe(true)
  })
  it("双源优先自带，失效配置不影响自带，订阅与无能力模型仅可使用外部服务", () => {
    const first = searchChoice("mixed", "hub", hub, model, null, service)
    expect(first.sources.map(s => s.target)).toEqual(["optional:A:fixture", "V:A:fixture"])
    expect(first.sources[0].summary).toBe("模型自带联网，不切换备用")
    expect(first.sources[0].notice).toContain("问题、历史、资料和附件")
    expect(first.sources[0].notice).toContain("不切换备用模型")
    const external = first.sources[1]
    expect(external.summary).toBe("仅发查询词给 SearXNG")
    expect(external.notice).toContain(service.endpoint)
    expect(external.notice).toContain("本轮问题")
    expect(external.notice).toContain("最多 160 字")
    expect(external.notice).toContain(hub.name)
    expect(external.notice).toContain("不切换备用模型")
    expect(searchChoice("mixed", "hub", hub, model, null, { ...service, invalid: true }).sources).toEqual([first.sources[0]])
    expect(searchChoice("mixed", "hub", hub, { ...model, web_search_mode: "none" }, null, service).sources).toEqual([external])
    expect(searchChoice("mixed", "responses", null, model, "direct", service).sources.map(s => s.target)).toEqual(["V:responses:direct"])
    expect(searchChoice("mixed", "responses", null, model, "direct").sources).toEqual([])
    expect(searchChoice("mixed", "hub", { ...hub, protocol: "codex_siwc" }, model, null).sources).toEqual([])
  })
  it("三态按会话和完整目标绑定，切换接收方或修订号不会自动转发", () => {
    const first = searchChoice("mixed", "hub", hub, model, null, service)
    expect(webSelection(first, null, "chat")).toMatchObject({ enabled: false, source: first.sources[0] })
    for (const duration of ["off", "once", "always"] as const) {
      const consent = { scope: "chat", target: first.sources[1].target, duration }
      expect(webSelection(first, consent, "chat")).toMatchObject({ duration, enabled: duration !== "off", source: first.sources[1] })
      expect(webSelection(first, consent, "next").enabled).toBe(false)
      for (const changed of [
        searchChoice("mixed", "hub", { ...hub, recipient_revision: "B" }, model, null, service),
        searchChoice("mixed", "hub", hub, model, null, { ...service, revision: "W" }),
        searchChoice("mixed", "hub", hub, model, null),
      ]) expect(webSelection(changed, consent, "chat").enabled).toBe(false)
    }
  })
  it("有可用源时默认仅展示单行短提示与详情按钮，不预先展开完整说明", () => {
    const choice = searchChoice("mixed", "hub", hub, model, null, service)
    const builtInHtml = renderToStaticMarkup(createElement(WebToggle, {
      choice, selection: webSelection(choice, null, "chat"), busy: false, open: true, onOpen() {}, onChange() {},
    }))
    expect(builtInHtml).toContain("模型自带联网，不切换备用")
    expect(builtInHtml).toContain('aria-expanded="false"')
    expect(builtInHtml).toContain(">详情<")
    expect(builtInHtml).not.toContain(choice.sources[0].notice)
    const externalSelection = webSelection(choice, { scope: "chat", target: choice.sources[1].target, duration: "once" }, "chat")
    const externalHtml = renderToStaticMarkup(createElement(WebToggle, {
      choice, selection: externalSelection, busy: false, open: true, onOpen() {}, onChange() {},
    }))
    expect(externalHtml).toContain("仅发查询词给 SearXNG")
    expect(externalHtml).toContain('aria-expanded="false"')
    expect(externalHtml).toContain(">详情<")
    expect(externalHtml).not.toContain(service.endpoint)
  })
  it("标题和摘要只作文本，拒绝伪域名和非网页链接，旧消息继续解析", () => {
    for (const link of ["file:///etc", "javascript:alert(1)", "data:text/html", "https://user@a.test", "//a.test"]) {
      expect(safeWebUrl(link)).toBeNull()
    }
    expect(parseWebCitations([ref, { ...ref, domain: "x.test" }, { ...ref, citation_id: "S1" }])).toEqual([ref])
    const html = renderToStaticMarkup(createElement(WebReferences, { items: [ref] }))
    expect(html).toContain('aria-expanded="false"')
    expect(html).toContain("&lt;b&gt;合成&lt;/b&gt;")
    expect(html).not.toContain("https://")
    expect(html).not.toContain("script")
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
