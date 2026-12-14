import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { expect, test } from "vitest"
import { SafeMarkdownContent } from "./SafeMarkdownContent"

const renderMarkdown = (content: string) =>
  renderToStaticMarkup(createElement(SafeMarkdownContent, { content }))

test("keeps GFM tables semantic, independently scrollable and aligned while rendering cell math", () => {
  const html = renderMarkdown([
    "| 指标 | 数值 |",
    "| :--- | ---: |",
    "| 绝对值 | $|x|$ |",
  ].join("\n"))
  expect(html).toContain('class="sn-markdown-table-scroll"')
  expect(html).toContain("<table>")
  expect(html).toContain('<th scope="col" style="text-align:right">数值</th>')
  expect(html).toContain('<td style="text-align:right">')
  expect(html).toContain('data-math-mode="inline"')
})

test("recovers paired emphasis next to Chinese punctuation and preserves literal stars and code", () => {
  const html = renderMarkdown([
    "**结论：**这里是解释。也可参考*（另一种方法）*继续比较。",
    "",
    String.raw`转义的 \*\*文字：\*\*保留；乘法 2 * 3；单边 **未完成。`,
    "",
    "代码 `**结论：**这里`。",
    "",
    "**公式：**$x^2$",
    "",
    "**MRTS：**表示替代率。",
    "",
    "```text",
    "**结论：**原样",
    "```",
  ].join("\n"))
  expect(html).toContain("<strong>结论</strong>：这里")
  expect(html).toContain("（<em>另一种方法</em>）继续")
  expect(html).toContain("转义的 **文字：**保留")
  expect(html).toContain("乘法 2 * 3")
  expect(html).toContain("**未完成")
  expect(html).toContain("<code>**结论：**这里</code>")
  expect(html).toContain("<strong>公式</strong>：<span")
  expect(html).toContain("<strong>MRTS</strong>：表示替代率")
  expect(html).toContain("**结论：**原样")
})

test("shows read-only task states from GFM while ignoring raw form controls", () => {
  const html = renderMarkdown([
    "- [x] 已读",
    "- [ ] 待复习",
    "",
    '<input type="text" value="untrusted">',
  ].join("\n"))
  expect(html.match(/type="checkbox"/g)).toHaveLength(2)
  expect(html.match(/class="task-list-item"/g)).toHaveLength(2)
  expect(html.match(/disabled=""/g)).toHaveLength(2)
  expect(html.match(/checked=""/g)).toHaveLength(1)
  expect(html).not.toContain("untrusted")
})

test("allowLocalNoteImages & onOpenSourceLink whitelist ONLY verified same-origin note-assets and sn-source links while blocking external URLs", () => {
  const nb = "11111111-2222-4333-8444-555555555555"
  const aid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
  const sid = "99999999-8888-4777-8666-555555555555"
  const md = [
    `![真题配图](/api/v1/notebooks/${nb}/note-assets/${aid}/content)`,
    "![外部追踪图](https://evil.example/tracker.png)",
    "![危险内联](data:image/svg+xml;base64,PHN2Zz4=)",
    `[数据库教材.pdf](sn-source://${sid})`,
    "[外部网站](https://evil.example/phish)",
  ].join("\n\n")

  const html = renderToStaticMarkup(
    createElement(SafeMarkdownContent, {
      content: md,
      allowLocalNoteImages: true,
      onOpenSourceLink: () => {},
    }),
  )
  expect(html).toContain(`/api/v1/notebooks/${nb}/note-assets/${aid}/content`)
  expect(html).toContain('class="sn-note-inline-img"')
  expect(html).toContain('class="sn-note-source-link"')
  expect(html).toContain("数据库教材.pdf")
  // External img, data URI img, and external links MUST NEVER render as <img> or <a href>
  expect(html).not.toContain("evil.example/tracker.png")
  expect(html).not.toContain("data:image/svg")
  expect(html).not.toContain('href="https://evil.example')
})

test("preserves single-tilde numeric ranges like 1~4 and 5~8 without false strikethrough while keeping ~~deleted~~", () => {
  const md = "典型序列：RTT 1~4 为 `1, 2, 4, 8`；RTT 5~8 为 `9, 10, 11, 12`；旧写法 ~~已废弃~~ 保留删除线。"
  const html = renderMarkdown(md)
  expect(html).toContain("RTT 1~4 为")
  expect(html).toContain("RTT 5~8 为")
  expect(html).toContain("<del>已废弃</del>")
  expect(html.match(/<del>/g)).toHaveLength(1)
})
