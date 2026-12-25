// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest"
import {
  copyTextSafely,
  extractSelectedText,
  extractTextFromRange,
} from "./extractSelectedText"

function makeKatexInline(tex: string, visualText: string, includeAnnotation = true): string {
  const annotation = includeAnnotation
    ? `<annotation encoding="application/x-tex">${tex}</annotation>`
    : ""
  return (
    `<span class="katex">` +
    `<span class="katex-mathml"><math><semantics><mrow>${visualText}</mrow>${annotation}</semantics></math></span>` +
    `<span class="katex-html" aria-hidden="true">${visualText}</span>` +
    `</span>`
  )
}

function makeKatexDisplay(tex: string, visualText: string, includeAnnotation = true): string {
  return `<span class="katex-display">${makeKatexInline(tex, visualText, includeAnnotation)}</span>`
}

describe("extractSelectedText", () => {
  afterEach(() => {
    document.body.innerHTML = ""
    vi.restoreAllMocks()
  })

  it("restores inline and block KaTeX formulas to LaTeX without mutating the live DOM", () => {
    const container = document.createElement("div")
    container.innerHTML =
      `<p>质能方程为 ${makeKatexInline("E = mc^2", "E=mc2")}，积分形式如下：</p>` +
      `<div class="sn-math-block-wrap"><button class="sn-math-copy-btn">复制 LaTeX</button>${makeKatexDisplay("\\int_0^1 x^2 \\, dx = \\frac{1}{3}", "∫01x2dx=1/3")}</div>` +
      `<p>其中系数恒正。</p>`
    document.body.appendChild(container)
    const snapshotBefore = container.innerHTML

    const range = document.createRange()
    range.selectNodeContents(container)
    const text = extractTextFromRange(range)

    expect(text).toBe(
      "质能方程为 $E = mc^2$，积分形式如下：\n\n$$\n\\int_0^1 x^2 \\, dx = \\frac{1}{3}\n$$\n\n其中系数恒正。",
    )
    // Live DOM MUST remain 100% untouched.
    expect(container.innerHTML).toBe(snapshotBefore)
  })

  it("removes duplicate katex-mathml when annotation is absent", () => {
    const container = document.createElement("div")
    container.innerHTML = `<p>公式 ${makeKatexInline("", "a+b", false)} 成立</p>`
    document.body.appendChild(container)

    const range = document.createRange()
    range.selectNodeContents(container)
    const text = extractTextFromRange(range)

    expect(text).toBe("公式 a+b 成立")
    expect(text).not.toContain("a+ba+b")
  })

  it("extracts full formula cleanly when selection starts and ends inside a single .katex element", () => {
    const container = document.createElement("div")
    container.innerHTML = `<p>${makeKatexInline("\\alpha + \\beta", "α+β")}</p>`
    document.body.appendChild(container)

    const katexEl = container.querySelector(".katex")!
    const range = document.createRange()
    range.selectNodeContents(katexEl)

    expect(extractTextFromRange(range)).toBe("$\\alpha + \\beta$")
  })

  it("extracts from window Selection and returns empty for collapsed selection", () => {
    const p = document.createElement("p")
    p.textContent = "边际效用递减规律"
    document.body.appendChild(p)

    const sel = window.getSelection()!
    sel.removeAllRanges()
    expect(extractSelectedText(sel)).toBe("")

    const range = document.createRange()
    range.selectNodeContents(p)
    sel.addRange(range)
    expect(extractSelectedText(sel)).toBe("边际效用递减规律")
    sel.removeAllRanges()
  })
})

describe("copyTextSafely", () => {
  afterEach(() => {
    document.body.innerHTML = ""
    vi.restoreAllMocks()
  })

  it("uses navigator.clipboard.writeText when available", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    })

    const ok = await copyTextSafely("$E = mc^2$")
    expect(ok).toBe(true)
    expect(writeText).toHaveBeenCalledWith("$E = mc^2$")
  })

  it("falls back to textarea + execCommand when clipboard API fails and cleans up temporary node", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("NotAllowedError"))
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    })
    const execCommand = vi.fn().mockReturnValue(true)
    Object.defineProperty(document, "execCommand", {
      value: execCommand,
      configurable: true,
    })

    const ok = await copyTextSafely("fallback text")
    expect(ok).toBe(true)
    expect(execCommand).toHaveBeenCalledWith("copy")
    expect(document.querySelectorAll("textarea").length).toBe(0)
  })
})
