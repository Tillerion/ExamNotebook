import { describe, expect, it } from "vitest"
import { getExamPaperPdfUrl, getExamPaperPreviewStreamUrl } from "./forgeApi"
import { formatExamMarkdownForWeb, splitExamWebBlocks } from "./forgeTextFormat"

const sheet = `# 数学模拟卷

## 一、选择题：每小题 4 分

1. 选择
A. 甲
B. 乙

## 二、解答题：每小题 12 分

2. 求函数的零点。
（1）求根。
（2）证明唯一。

3. （16 分）证明命题。
（1）若 x > 0。
（2）若 x = 0。
（3）若 x < 0。

## 参考答案

2. 答案：见解析。
`

describe("卷面智能留白", () => {
  it("按分值与子问为主观题留白，排除客观题和卷末答案", () => {
    const formatted = formatExamMarkdownForWeb(sheet)
    const compact = splitExamWebBlocks(formatted, "off")
    const standard = splitExamWebBlocks(formatted, "standard")
    const roomy = splitExamWebBlocks(formatted, "roomy")
    expect(compact.filter((block) => block.kind === "writing_question")).toEqual([])
    expect(standard.flatMap((block) => block.kind === "writing_question" ? [block.heightMm] : [])).toEqual([60, 73])
    expect(roomy.flatMap((block) => block.kind === "writing_question" ? [block.heightMm] : [])).toEqual([105, 108])
    expect(standard.at(-1)).toMatchObject({ kind: "numbered_answer", num: "2." })
  })

  it("预览和导出 URL 使用同一个留白选项", () => {
    expect(getExamPaperPdfUrl("c", "e", { smartWhitespace: "off" })).toContain("&smart_whitespace=off")
    expect(getExamPaperPreviewStreamUrl("c", "e", { smartWhitespace: "off" })).toContain("&smart_whitespace=off")
  })
})
