import { createElement } from "react"
import { renderToStaticMarkup } from "react-dom/server"
import { expect, test } from "vitest"
import { evidenceTerms, highlightEvidenceText } from "./evidenceHighlights"
import { SafeMarkdownContent, SafePlainMathContent } from "./SafeMarkdownContent"

test("highlights complete Chinese terms and whole English keywords in the original text", () => {
  const terms = evidenceTerms("什么是吉芬商品？它和 RAG 有什么关系？")
  const input = "吉芬商品、吉芬商品、rag，storage。"
  const rendered = renderToStaticMarkup(
    createElement("span", {}, highlightEvidenceText(input, terms)),
  )
  expect(rendered.match(/>吉芬商品<\/mark>/g)).toHaveLength(2)
  expect(rendered).toContain(">rag</mark>")
  expect(rendered).toContain("，storage。")
})

test("renders math and code as usual while highlighting excerpt prose", () => {
  const content = '吉芬商品 $x^2$ 与 `吉芬商品` \n\n- **吉芬商品**'
  const terms = evidenceTerms("吉芬商品是什么")
  const markdown = renderToStaticMarkup(createElement(SafeMarkdownContent, {
    content, matchTerms: terms,
  }))
  expect(markdown.match(/>吉芬商品<\/mark>/g)).toHaveLength(2)
  expect(markdown).toContain("<code>吉芬商品</code>")
  expect(markdown).toContain('data-math-mode="inline"')
  const literal = renderToStaticMarkup(createElement(SafePlainMathContent, {
    content: '<img> 吉芬商品 $x^2$', matchTerms: terms,
  }))
  expect(literal).toContain("&lt;img&gt;")
  expect(literal).toContain(">吉芬商品</mark>")
  expect(literal).toContain('data-math-mode="inline"')
})
