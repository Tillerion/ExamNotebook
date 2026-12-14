import { describe, expect, test } from "vitest"
import { resolveShikiLanguage } from "../markdown/shikiHighlighter"
import { getExamPaperPreviewStreamUrl } from "./forgeApi"
import {
  formatExamMarkdownForWeb,
  splitExamWebBlocks,
  stripExamEmphasisAsterisks,
  stripInlineCitationNoise,
} from "./forgeTextFormat"
import { consumeForgeTutorDraft, consumeForgeTutorPrompt, dispatchForgeTutorPrompt } from "./ReaderSelectionToolbar"
import {
  compactSourceLabel,
  getForgeShowSources,
  inferSourceKindFromName,
} from "./SourceChip"
import { markdownToSimpleMindMapTree } from "./simpleMindMapAdapter"

describe("UX remediation anti-regression checks", () => {
  test("SourceChip strips verbose prefixes and infers all 7 source kinds", () => {
    expect(compactSourceLabel("（依据：微观经济学重点回顾.md 第 3 行）")).toBe("微观经济学重点回顾 第 3 行")
    expect(compactSourceLabel("来源：sample.pdf")).toBe("sample")
    expect(compactSourceLabel("一个非常非常非常非常非常长的文件标题测试.pdf", 12)).toMatch(/…$/)

    expect(inferSourceKindFromName("lecture.pdf")).toBe("pdf")
    expect(inferSourceKindFromName("notes.md")).toBe("markdown")
    expect(inferSourceKindFromName("paper.docx")).toBe("document")
    expect(inferSourceKindFromName("deck.pptx")).toBe("presentation")
    expect(inferSourceKindFromName("sheet.xlsx")).toBe("spreadsheet")
    expect(inferSourceKindFromName("diagram.png")).toBe("image")
    expect(inferSourceKindFromName("plain.txt")).toBe("text")
  })

  test("Forge global show-sources preference defaults to false", () => {
    expect(getForgeShowSources()).toBe(false)
  })

  test("Shiki resolver maps mainstream languages (C/C++/Java/Python/Go/Rust/SQL/LaTeX)", () => {
    expect(resolveShikiLanguage("cpp").shikiLang).toBe("cpp")
    expect(resolveShikiLanguage("c++").shikiLang).toBe("cpp")
    expect(resolveShikiLanguage("py").shikiLang).toBe("python")
    expect(resolveShikiLanguage("java").shikiLang).toBe("java")
    expect(resolveShikiLanguage("go").shikiLang).toBe("go")
    expect(resolveShikiLanguage("rust").shikiLang).toBe("rust")
    expect(resolveShikiLanguage("sql").shikiLang).toBe("sql")
    expect(resolveShikiLanguage("latex").shikiLang).toBe("latex")
    expect(resolveShikiLanguage("").shikiLang).toBeNull()
  })

  test("Card mindmap renders opaque pastel cards on all levels in both light and dark modes", () => {
    const md = "# 根主题\n## 一级\n- 二级\n  - 三级叶节点\n    - 四级叶节点"
    for (const isDark of [false, true]) {
      const root = markdownToSimpleMindMapTree(md, "根主题", "card", isDark)
      const lvl1 = root.children[0]
      const lvl2 = lvl1.children[0]
      const lvl3 = lvl2.children[0]
      const lvl4 = lvl3.children[0]
      for (const node of [root, lvl1, lvl2, lvl3, lvl4]) {
        expect(node.data.fillColor).toBeTruthy()
        expect(node.data.fillColor).not.toBe("transparent")
        expect(node.data.borderWidth).toBeGreaterThanOrEqual(1)
      }
    }
  })

  test("#3 Exam preview stream URL never contains .pdf or /pdf to prevent IDM interception", () => {
    const url = getExamPaperPreviewStreamUrl("nb-1", "asset-2", { mode: "student", revision: 3 })
    expect(url).toContain("/preview-stream?")
    expect(url.toLowerCase()).not.toContain("/pdf")
    expect(url.toLowerCase()).not.toContain(".pdf")
  })

  test("#4/#5 Web exam formatter cleans citation noise, duplicate scores, answer blanks, choice bullets & callouts", () => {
    expect(stripInlineCitationNoise("结论成立。（依据：微观讲义.pdf 第 8 页）")).toBe("结论成立。")
    expect(stripInlineCitationNoise("公式如下 [依据：P12]")).toBe("公式如下")

    const raw = [
      "## 一、单项选择题（15 题，每题 2 分，共 30 分）",
      "1.（2 分）弹性绝对值是多少？（依据：微观经济学.pdf 第 12 页） 答：____",
      "- A. 1",
      "- B. 2",
      "> **参考答案**：A。",
      "> **解析与得分点**：中点法计算得 1。",
    ].join("\n")
    const formatted = formatExamMarkdownForWeb(raw)
    expect(formatted).not.toContain("（2 分）")
    expect(formatted).not.toContain("答：____")
    expect(formatted).not.toContain("依据：")
    expect(formatted).not.toContain("- A.")
    expect(formatted).toContain("？\n\nA. 1")
    expect(formatted).toContain("**[答案]**")
    expect(formatted).toContain("**[解析]**")
    expect(formatted).not.toContain("> **参考答案**")

    const plainKey = formatExamMarkdownForWeb("## 参考答案与解析\n\n1. 答案：B\n解析：直接得出。")
    expect(plainKey).toContain("**1.** **[答案]** B")
    expect(plainKey).toContain("**[解析]** 直接得出。")
    const ansBlocks = splitExamWebBlocks(plainKey)
    const numAnsBlk = ansBlocks.find((b) => b.kind === "numbered_answer")
    expect(numAnsBlk).toBeDefined()
    if (numAnsBlk && numAnsBlk.kind === "numbered_answer") {
      expect(numAnsBlk.num).toBe("1.")
      expect(numAnsBlk.bodyMarkdown).toContain("**[答案]** B")
      expect(numAnsBlk.bodyMarkdown).toContain("**[解析]** 直接得出。")
    }

    const withFig = [
      "## 四、解答题：本题共 1 小题，共 13 分。",
      "",
      "9. (13 分) 在四棱锥 $P-ABCD$ 中，求证 $PB \\parallel$ 平面 $AEC$。",
      "",
      "```svg",
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 260 200"><line x1="10" y1="10" x2="200" y2="180" stroke="#111"/></svg>',
      "```",
    ].join("\n")
    const webBlocks = splitExamWebBlocks(formatExamMarkdownForWeb(withFig))
    const paired = webBlocks.find((b) => b.kind === "question_with_svg")
    expect(paired).toBeDefined()
    if (paired && paired.kind === "question_with_svg") {
      expect(paired.stemMarkdown).toContain("在四棱锥")
      expect(paired.svgMarkdown).toContain("<svg")
    }

    // Strip all noisy ** / * outside math & code while preserving $a * b$ and `int *p`
    expect(stripExamEmphasisAsterisks("**(1) (4 分)** 由 $a * b = 6$ 且 `int *p` 及 *斜体*")).toBe(
      "(1) (4 分) 由 $a * b = 6$ 且 `int *p` 及 斜体",
    )
    const dirtyWeb = formatExamMarkdownForWeb(
      "**1.** 已知集合 $A$\n*全部选对*\n\n**(1) (4 分)** 由 $e = 1$ 得结果。",
    )
    expect(dirtyWeb).not.toContain("**1.**")
    expect(dirtyWeb).not.toContain("*全部")
    expect(dirtyWeb).not.toContain("(4 分)**")
    expect(dirtyWeb).toContain("1. 已知集合 $A$")
    expect(dirtyWeb).toContain("(1) (4 分) 由 $e = 1$ 得结果。")
  })

  test("#6 Forge Ask-AI prompt handoff isolates prompts per notebook", () => {
    const store = new Map<string, string>()
    const prevWindow = (globalThis as { window?: unknown }).window
    ;(globalThis as { window?: unknown }).window = {
      sessionStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => store.set(k, v),
        removeItem: (k: string) => store.delete(k),
      },
      dispatchEvent: () => true,
    }
    try {
      dispatchForgeTutorPrompt("请讲解这道错题", "nb-econ")
      expect(consumeForgeTutorPrompt("nb-other")).toBeNull()
      expect(consumeForgeTutorPrompt("nb-econ")).toBe("请讲解这道错题")
      // Consumed once
      expect(consumeForgeTutorPrompt("nb-econ")).toBeNull()
      const selection = { asset_id: "exam-test", revision: 3, question_ids: ["q1-1"], mode: "student" as const, screenshots: true }
      dispatchForgeTutorPrompt("讲解试卷题目", "nb-econ", selection, "target-conversation")
      expect(consumeForgeTutorDraft("nb-econ", "other-conversation")).toBeNull()
      expect(consumeForgeTutorDraft("nb-econ", "target-conversation")).toEqual({ prompt: "讲解试卷题目", examSelection: selection })
    } finally {
      if (prevWindow === undefined) {
        delete (globalThis as { window?: unknown }).window
      } else {
        ;(globalThis as { window?: unknown }).window = prevWindow
      }
    }
  })
})
