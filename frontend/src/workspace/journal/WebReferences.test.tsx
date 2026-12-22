// @vitest-environment jsdom
import { act } from "react"
import { createRoot } from "react-dom/client"
import { afterEach, expect, it, vi } from "vitest"
import { parseHistoryMessageContent } from "./turnStream"
import { WebReferences, parseWebCitations } from "./WebReferences"
import { SafeMarkdownContent } from "./SafeMarkdownContent"

const ref = { citation_id: "W1", title: "题型分析", domain: "learn.test", url: "https://learn.test/1" }

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  document.body.replaceChildren()
})

it("旧快照允许缺摘录，拒绝伪主机、凭据、非网页地址和歧义编号，不重排 W 编号", () => {
  const history = parseHistoryMessageContent({
    schema_version: 4, mode: "mixed", provider: "hub", raw_text: "回答", citations: [],
    web_citations: [ref, { ...ref, citation_id: "W2", url: "javascript:alert(1)" },
      { ...ref, citation_id: "W3", snippet: null }],
  })
  expect(history.kind).toBe("v4")
  if (history.kind === "v4") expect(history.answer.web_citations).toEqual([
    { ...ref, snippet: "" }, { ...ref, citation_id: "W3", snippet: "" },
  ])
  for (const url of ["https://@learn.test", "https://x@learn.test", "https:///learn.test",
    "https://learn.test:0", "http://other.test", "data:text/html", "//learn.test", "file:///x"]) {
    expect(parseWebCitations([{ ...ref, url }])).toEqual([])
  }
  expect(parseWebCitations([ref, { ...ref, url: "https://learn.test/2" }])).toEqual([])
  for (const domain of ["bad..test", "-bad.test", "bad_host.test"]) {
    expect(parseWebCitations([{ ...ref, domain, url: "https://" + domain }])).toEqual([])
  }
})

it("按栏宽计余量，同站两条分别定位，展开前后均不自动请求或打开网站", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true)
  let resize = () => {}
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback: () => void) { resize = callback }
    observe() {}
    disconnect() {}
  })
  vi.stubGlobal("matchMedia", () => ({ matches: true }))
  vi.stubGlobal("fetch", vi.fn())
  vi.stubGlobal("open", vi.fn())
  const host = document.createElement("div")
  document.body.append(host)
  const root = createRoot(host)
  const items = Array.from({ length: 10 }, (_, index) => ({ ...ref, citation_id: "W" + (index + 1),
    snippet: "<img src='https://x.test'>", url: "https://learn.test/" + index }))
  await act(async () => root.render(<WebReferences items={items}>
    <SafeMarkdownContent content={"回看 [W10]，无匹配 [W11]，代码 `[W1]`。"} />
  </WebReferences>))
  const get = (selector: string) => host.querySelector<HTMLElement>(selector)!
  const click = (selector: string) => act(() => get(selector).click())
  const passive = () => {
    expect(host.querySelector("img,link,iframe,script,[href],[src]")).toBeNull()
    expect(window.open).not.toHaveBeenCalled()
    expect(fetch).not.toHaveBeenCalled()
  }
  expect(host.querySelectorAll(".sn-web-inline")).toHaveLength(1)
  expect(get(".sn-web-heading button").textContent).toContain("1 个网站 · 10 项")
  expect(get(".sn-web-more").textContent).toContain("还有 6 项")
  expect(host.querySelector("[data-web-id]")).toBeNull()
  Object.defineProperty(get(".sn-web-refs"), "clientWidth", { value: 700 })
  act(resize)
  expect(get(".sn-web-more").textContent).toContain("还有 3 项")
  passive()
  click(".sn-web-more")
  expect(get(".is-target").dataset.webId).toBe("W8")
  expect(get(".is-target p").textContent).toBe(items[7].snippet)
  expect(host.querySelectorAll("[data-web-id]")).toHaveLength(10)
  click(".sn-web-heading button")
  expect(host.querySelector("[data-web-id]")).toBeNull()
  click(".sn-web-inline")
  expect(get(".is-target").dataset.webId).toBe("W10")
  passive()
  click(".is-target button")
  expect(window.open).toHaveBeenCalledExactlyOnceWith("https://learn.test/9", "_blank", "noopener,noreferrer")
  act(() => root.unmount())
})
