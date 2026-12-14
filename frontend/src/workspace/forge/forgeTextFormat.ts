import type { ExamSmartWhitespace } from "./forgeApi"

const INLINE_CITATION_NOISE_RE =
  /\s*(?:（(?:依据|出处|来源|参考来源)\s*[：:][^（）\n]{1,120}）|\((?:依据|出处|来源|参考来源)\s*[：:][^()\n]{1,120}\)|\[(?:依据|出处|来源|参考来源)\s*[：:][^\[\]\n]{1,120}\]|【(?:依据|出处|来源|参考来源)\s*[：:][^【】\n]{1,120}】)/g

const TRAILING_ANSWER_BLANK_RE =
  /(?:[\s\u3000]*(?:参考)?答\s*[：:]\s*(?:[_＿—\-]{2,}|（\s*）|\(\s*\))\s*)+$/

const UNIFORM_SECTION_SCORE_RE = /(?:每(?:小)?题|×|\*|x)\s*(\d+(?:\.\d+)?)\s*分/i
const LEADING_REPEAT_SCORE_RE =
  /^((?:\*\*)?(?:\d+\s*[.、．]\s*|第\s*\d+\s*题\s*))[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[)）]\s*/
const BULLETED_CHOICE_RE = /^[-*+•]\s+([A-F]\s*[.、．]\s+.+)$/
const QUOTE_ANS_KEY_RE = /^>\s*(?:\*\*)?[\[【]?(?:参考答案|标准答案|参考解答|答案)[\]】]?(?:\*\*)?[：:]\s*(.*)$/
const QUOTE_ANS_EXP_RE = /^>\s*(?:\*\*)?[\[【]?(?:解析与得分点|解析|评分标准|教师解析)[\]】]?(?:\*\*)?[：:]\s*(.*)$/
const PLAIN_NUMBERED_ANS_RE = /^(?:\*\*)?(\d+)\s*[.、．]\s*(?:\*\*)?[\[【]?(?:参考答案|标准答案|参考解答|答案)[\]】]?(?:\*\*)?[：:]\s*(.*)$/
const PLAIN_ANS_KEY_RE = /^(?:\*\*)?[\[【]?(?:参考答案|标准答案|参考解答|答案)[\]】]?(?:\*\*)?[：:]\s*(.*)$/
const PLAIN_ANS_EXP_RE = /^(?:\*\*)?[\[【]?(?:解析与得分点|解析|评分标准|教师解析)[\]】]?(?:\*\*)?[：:]\s*(.*)$/
const SUBJECTIVE_SECTION_RE = /计算|解答|简答|论述|证明|分析|综合|作图|应用|案例|翻译|作文|材料题|实验题|问答/
const OBJECTIVE_SECTION_RE = /选[择擇]|单选|多选|不定项|填空|判断|客观/
const ANSWER_SECTION_RE = /^#{1,4}\s+(?:【)?(?:参考答案|标准答案|参考解答|答案与解析|答案及解析|答案与评分标准|评分标准|试题解析)/
const TOP_QUESTION_START_RE = /^(?:\*\*)?(?:\d+\s*[、．](?:\*\*)?\s*|\d+\s*\.(?:\*\*)?(?:\s+|(?=[（(【\u4e00-\u9fff]))|第\s*\d+\s*题)/
const QUESTION_SCORE_RE = /[（(]\s*(\d+(?:\.\d+)?)\s*分\s*[)）]/
const WRITING_SUBQUESTION_RE = /^(?:\*\*)?[（(]\s*(?:\d+|[ivxIVX]+)\s*[)）]/
const CHOICE_OPTION_RE = /^(?:[-*+•]\s+)?(?:\*\*)?[A-F]\s*[.、．](?:\*\*)?\s+/

type CompactExamWebBlock =
  | { kind: "markdown"; content: string }
  | { kind: "question_with_svg"; stemMarkdown: string; svgMarkdown: string }
  | { kind: "numbered_answer"; num: string; bodyMarkdown: string }
  | { kind: "answer_key_break" }

export type ExamWebBlock = CompactExamWebBlock
  | { kind: "writing_question"; heightMm: number; blocks: CompactExamWebBlock[] }

function writingHeightMm(points: number, subquestions: number, level: ExamSmartWhitespace): number {
  const standard = Math.min(80, 39 + 2 * Math.max(0, Math.floor(points) - 4) + 5 * Math.max(0, subquestions - 1))
  return level === "roomy" ? Math.max(105, standard + 35) : standard
}

function isCompactRightPlaceableSvg(svgBody: string): boolean {
  const vb = /viewBox\s*=\s*["']([^"']+)["']/i.exec(svgBody)
  if (!vb) return false
  const parts = vb[1]
    .trim()
    .split(/[\s,]+/)
    .map((n) => Number(n))
  if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n))) return false
  const [, , w, h] = parts
  if (w <= 0 || h <= 0) return false
  return w <= 420 && w / h <= 1.95
}

/**
 * Split formatted exam Markdown into normal segments and side-by-side (left stem + right SVG)
 * subjective question blocks so desktop Web mirrors the publication PDF layout.
 */
function splitCompactExamWebBlocks(
  formattedMarkdown: string,
  inSubjectiveSection = false,
): CompactExamWebBlock[] {
  if (!formattedMarkdown) return []
  const lines = formattedMarkdown.split("\n")
  const blocks: CompactExamWebBlock[] = []
  let buffer: string[] = []
  let inAnswerSection = false
  let currentQuestionStartInBuffer: number | null = null

  const flushBuffer = () => {
    const joined = buffer.join("\n").trim()
    if (joined) {
      blocks.push({ kind: "markdown", content: joined })
    }
    buffer = []
    currentQuestionStartInBuffer = null
  }

  let i = 0
  while (i < lines.length) {
    const raw = lines[i]
    const trimmed = raw.trim()

    if (/^##\s+/.test(trimmed) || ANSWER_SECTION_RE.test(trimmed)) {
      const enteringAnswerKey = !inAnswerSection && ANSWER_SECTION_RE.test(trimmed)
      if (enteringAnswerKey) {
        // Trim trailing orphan `---` right before the answer key page break
        while (buffer.length > 0 && (!buffer[buffer.length - 1].trim() || /^[-*_]{3,}$/.test(buffer[buffer.length - 1].trim()))) {
          buffer.pop()
        }
        flushBuffer()
        if (blocks.length > 0) {
          blocks.push({ kind: "answer_key_break" })
        }
      }
      inAnswerSection = ANSWER_SECTION_RE.test(trimmed)
      const label = trimmed.split(/[:：]/, 1)[0]
      inSubjectiveSection = !inAnswerSection && !OBJECTIVE_SECTION_RE.test(label) && SUBJECTIVE_SECTION_RE.test(label)
      currentQuestionStartInBuffer = null
      buffer.push(raw)
      i += 1
      continue
    }

    if (/^[-*_]{3,}$/.test(trimmed)) {
      currentQuestionStartInBuffer = null
      buffer.push(raw)
      i += 1
      continue
    }

    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim().toLowerCase()
      const fenceLines = [raw]
      i += 1
      while (i < lines.length) {
        fenceLines.push(lines[i])
        if (lines[i].trim().startsWith("```")) {
          i += 1
          break
        }
        i += 1
      }
      const fenceText = fenceLines.join("\n")
      if (
        lang === "svg" &&
        inSubjectiveSection &&
        !inAnswerSection &&
        currentQuestionStartInBuffer !== null &&
        isCompactRightPlaceableSvg(fenceText)
      ) {
        const beforeStem = buffer.slice(0, currentQuestionStartInBuffer).join("\n").trim()
        const stemChunk = buffer.slice(currentQuestionStartInBuffer).join("\n").trim()
        if (beforeStem) {
          blocks.push({ kind: "markdown", content: beforeStem })
        }
        if (stemChunk) {
          blocks.push({
            kind: "question_with_svg",
            stemMarkdown: stemChunk,
            svgMarkdown: fenceText,
          })
          buffer = []
          currentQuestionStartInBuffer = null
          continue
        }
      }
      buffer.push(fenceText)
      currentQuestionStartInBuffer = null
      continue
    }

    // Group numbered answer key (`**1.** **[答案]** ...` + following `**[解析]** ...` & option steps)
    // so `[答案]` and `[解析]` align in the exact same column in Web, mirroring PDF layout
    const numAnsWeb = inAnswerSection ? trimmed.match(/^\*\*(\d+)\.\*\*\s+(\*\*\[答案\]\*\*.*)$/) : null
    if (numAnsWeb) {
      flushBuffer()
      const qNum = numAnsWeb[1]
      const ansLines = [numAnsWeb[2]]
      i += 1
      while (i < lines.length) {
        const nxtRaw = lines[i]
        const nxtTrim = nxtRaw.trim()
        if (!nxtTrim) {
          // Peek past blank lines to see if `**[解析]**` continues this answer item
          let k = i + 1
          while (k < lines.length && !lines[k].trim()) k += 1
          const afterBlank = k < lines.length ? lines[k].trim() : ""
          if (
            afterBlank.startsWith("**[解析]**") ||
            /^(?:\*\*)?[A-F]\s*[.、．：:]/.test(afterBlank)
          ) {
            ansLines.push("")
            i += 1
            continue
          }
          break
        }
        if (
          nxtTrim.startsWith("##") ||
          /^[-*_]{3,}$/.test(nxtTrim) ||
          /^\*\*\d+\.\*\*\s+\*\*\[答案\]\*\*/.test(nxtTrim) ||
          TOP_QUESTION_START_RE.test(nxtTrim)
        ) {
          break
        }
        ansLines.push(nxtRaw)
        i += 1
      }
      blocks.push({
        kind: "numbered_answer",
        num: `${qNum}.`,
        bodyMarkdown: ansLines.join("\n").trim(),
      })
      continue
    }

    if (
      inSubjectiveSection &&
      !inAnswerSection &&
      !raw.startsWith(" ") &&
      !raw.startsWith("\t") &&
      TOP_QUESTION_START_RE.test(trimmed)
    ) {
      currentQuestionStartInBuffer = buffer.length
    }

    buffer.push(raw)
    i += 1
  }

  flushBuffer()
  return blocks
}

export function splitExamWebBlocks(
  formattedMarkdown: string,
  level: ExamSmartWhitespace = "off",
  section = "",
): ExamWebBlock[] {
  const startsSubjective = SUBJECTIVE_SECTION_RE.test(section) && !OBJECTIVE_SECTION_RE.test(section)
  if (level === "off") return splitCompactExamWebBlocks(formattedMarkdown, startsSubjective)

  const lines = formattedMarkdown.split("\n")
  const blocks: ExamWebBlock[] = []
  let emittedThrough = 0
  let question: { start: number; points: number; subquestions: number; hasChoices: boolean } | undefined
  let sectionPoints = Number(UNIFORM_SECTION_SCORE_RE.exec(section)?.[1] ?? 0)
  let isSubjective = startsSubjective
  let isObjective = OBJECTIVE_SECTION_RE.test(section)
  let isAnswerKey = false
  let inFence = false
  let inMath = false
  let inNotices = false

  function finishQuestion(end: number) {
    if (question && !question.hasChoices && (isSubjective || question.subquestions > 0)) {
      blocks.push(...splitCompactExamWebBlocks(lines.slice(emittedThrough, question.start).join("\n")))
      blocks.push({
        kind: "writing_question",
        heightMm: writingHeightMm(question.points, question.subquestions, level),
        blocks: splitCompactExamWebBlocks(lines.slice(question.start, end).join("\n"), true),
      })
      emittedThrough = end
    }
    question = undefined
  }

  for (const [lineIndex, raw] of lines.entries()) {
    const line = raw.trim()
    if (line.startsWith("```")) {
      inFence = !inFence
      continue
    }
    if (inFence) continue
    if (line.startsWith("$$") && !line.slice(2).includes("$$")) {
      inMath = !inMath
      continue
    }
    if (inMath) continue

    if (/^#{1,2}\s+/.test(line) || ANSWER_SECTION_RE.test(line)) {
      finishQuestion(lineIndex)
      const label = line.split(/[:：]/, 1)[0]
      isAnswerKey = ANSWER_SECTION_RE.test(line)
      isObjective = OBJECTIVE_SECTION_RE.test(label)
      isSubjective = !isObjective && !isAnswerKey && SUBJECTIVE_SECTION_RE.test(label)
      sectionPoints = Number(UNIFORM_SECTION_SCORE_RE.exec(line)?.[1] ?? 0)
      inNotices = false
    } else if (/^[-*_]{3,}$/.test(line) || /^\*\*\[(?:答案|解析)\]\*\*/.test(line)) {
      finishQuestion(lineIndex)
    } else if (/^(?:\*\*)?注意事项[：:]?(?:\*\*)?$/.test(line)) {
      inNotices = true
    } else if (!isAnswerKey && !isObjective && !inNotices && raw === raw.trimStart() && TOP_QUESTION_START_RE.test(line)) {
      finishQuestion(lineIndex)
      question = { start: lineIndex, points: Number(QUESTION_SCORE_RE.exec(line)?.[1] ?? sectionPoints), subquestions: 0, hasChoices: false }
    } else if (question) {
      if (WRITING_SUBQUESTION_RE.test(line)) question.subquestions += 1
      if (CHOICE_OPTION_RE.test(line)) question.hasChoices = true
    }
  }
  finishQuestion(lines.length)
  blocks.push(...splitCompactExamWebBlocks(lines.slice(emittedThrough).join("\n"), startsSubjective && emittedThrough === 0))
  return blocks
}

/**
 * Strip Markdown emphasis asterisks (bold/italic and stray stars) outside `$math$`
 * and `` `code` `` spans so Web exam sheets render clean regular weight with zero stray `*`.
 */
export function stripExamEmphasisAsterisks(text: string): string {
  if (!text || !text.includes("*")) return text
  const out: string[] = []
  let i = 0
  const n = text.length
  while (i < n) {
    if (text[i] === "`") {
      const end = text.indexOf("`", i + 1)
      if (end !== -1) {
        out.push(text.slice(i, end + 1))
        i = end + 1
        continue
      }
    }
    if (text.startsWith("$$", i)) {
      const end = text.indexOf("$$", i + 2)
      if (end !== -1) {
        out.push(text.slice(i, end + 2))
        i = end + 2
        continue
      }
    }
    if (text[i] === "$" && (i === 0 || text[i - 1] !== "\\")) {
      let end = i + 1
      let found = -1
      while (end < n) {
        if (text[end] === "$" && text[end - 1] !== "\\") {
          found = end
          break
        }
        end += 1
      }
      if (found !== -1 && found > i + 1) {
        out.push(text.slice(i, found + 1))
        i = found + 1
        continue
      }
    }
    if (text.startsWith("**", i)) {
      while (i < n && text[i] === "*") i += 1
      continue
    }
    if (text[i] === "*") {
      const prevCh = i > 0 ? text[i - 1] : ""
      const nextCh = i + 1 < n ? text[i + 1] : ""
      if (prevCh === " " && nextCh === " ") {
        out.push("*")
      }
      i += 1
      continue
    }
    out.push(text[i])
    i += 1
  }
  return out.join("")
}

/**
 * Fallback cleaner removing inline source citation clutter such as `（依据：...）` or `[依据：...]`.
 */
export function stripInlineCitationNoise(text: string): string {
  if (!text) return ""
  return text
    .replace(INLINE_CITATION_NOISE_RE, "")
    .replace(/[ \t]+([。，、；：！？])/g, "$1")
}

/**
 * Normalize legacy & new exam Markdown for web sheet rendering so it matches the
 * ChatGPT-Work publication aesthetic (no citation clutter, no duplicate `(1分)`,
 * no `答：____`, no bulleted choice dots, clean navy inline `答案` instead of heavy gray callout boxes).
 */
export function formatExamMarkdownForWeb(markdown: string, section = ""): string {
  if (!markdown) return ""
  const lines = stripInlineCitationNoise(markdown)
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .replace(/^\s*绝密\s*[★*☆]\s*启用前\s*$/gm, "")
    .split("\n")

  const out: string[] = []
  let sectionPoints = Number(UNIFORM_SECTION_SCORE_RE.exec(section)?.[1] ?? 0)
  let i = 0
  const n = lines.length

  while (i < n) {
    const raw = lines[i]
    const trimmed = raw.trim()

    // Preserve fenced code / svg blocks verbatim
    if (trimmed.startsWith("```")) {
      out.push(raw)
      i += 1
      while (i < n) {
        out.push(lines[i])
        if (lines[i].trim().startsWith("```")) {
          i += 1
          break
        }
        i += 1
      }
      continue
    }

    // Track whether the current section heading already specifies per-question points
    if (/^##\s+/.test(trimmed)) {
      sectionPoints = Number(UNIFORM_SECTION_SCORE_RE.exec(trimmed)?.[1] ?? 0)
      out.push(raw)
      i += 1
      continue
    }

    // Merge legacy answer blockquotes (> **参考答案** + > **解析与得分点**) into crisp inline `**答案**`
    if (trimmed.startsWith(">") && (QUOTE_ANS_KEY_RE.test(trimmed) || QUOTE_ANS_EXP_RE.test(trimmed))) {
      const qLines: string[] = []
      while (i < n && lines[i].trim().startsWith(">")) {
        const cur = lines[i].trim()
        if (cur !== ">") qLines.push(cur)
        i += 1
      }
      if (qLines.length > 0) {
        const firstKey = qLines[0].match(QUOTE_ANS_KEY_RE)
        if (firstKey) {
          const keyBody = firstKey[1].trim()
          const expParts: string[] = []
          for (let j = 1; j < qLines.length; j += 1) {
            const expM = qLines[j].match(QUOTE_ANS_EXP_RE)
            if (expM) {
              if (expM[1].trim()) expParts.push(expM[1].trim())
            } else {
              expParts.push(qLines[j].replace(/^>\s?/, "").trim())
            }
          }
          if (expParts.length > 0) {
            out.push(`**[答案]** ${stripExamEmphasisAsterisks(keyBody)}`)
            out.push("")
            out.push(`**[解析]** ${stripExamEmphasisAsterisks(expParts[0])}`)
            for (let k = 1; k < expParts.length; k += 1) {
              out.push(stripExamEmphasisAsterisks(expParts[k]))
            }
          } else {
            out.push(`**[答案]** ${stripExamEmphasisAsterisks(keyBody)}`)
          }
        } else {
          const firstExp = qLines[0].match(QUOTE_ANS_EXP_RE)
          const head = firstExp ? firstExp[1].trim() : qLines[0].replace(/^>\s?/, "").trim()
          out.push(`**[解析]** ${stripExamEmphasisAsterisks(head)}`)
          for (let k = 1; k < qLines.length; k += 1) {
            out.push(stripExamEmphasisAsterisks(qLines[k].replace(/^>\s?/, "").trim()))
          }
        }
      }
      continue
    }

    // Normalize plain numbered answer key lines (`1. 答案：B`) to plain inline `[答案]`
    const plainNumAns = trimmed.match(PLAIN_NUMBERED_ANS_RE)
    if (plainNumAns) {
      out.push(`**${plainNumAns[1]}.** **[答案]** ${stripExamEmphasisAsterisks(plainNumAns[2].trim())}`)
      i += 1
      continue
    }

    // Normalize plain inline `答案：...` / `解析：...` to plain inline `[答案]` / `[解析]` (no border box)
    const plainAns = trimmed.match(PLAIN_ANS_KEY_RE)
    if (plainAns) {
      out.push(`**[答案]** ${stripExamEmphasisAsterisks(plainAns[1].trim())}`)
      i += 1
      continue
    }
    const plainExp = trimmed.match(PLAIN_ANS_EXP_RE)
    if (plainExp) {
      out.push(`**[解析]** ${stripExamEmphasisAsterisks(plainExp[1].trim())}`)
      i += 1
      continue
    }

    // Strip bullet dots from `- A. ...` choice lists
    const bulletChoice = trimmed.match(BULLETED_CHOICE_RE)
    if (bulletChoice) {
      const prev = out[out.length - 1]
      if (prev && prev.trim() !== "" && !/^[A-F]\s*[.、．]\s+/.test(prev.trim())) {
        out.push("")
      }
      out.push(`${stripExamEmphasisAsterisks(bulletChoice[1])}  `)
      i += 1
      continue
    }

    // Keep trailing line-breaks on plain `A. ...` option lines so Markdown doesn't glue them together
    if (/^(?:\*\*)?[A-F]\s*[.、．](?:\*\*)?\s+/.test(trimmed)) {
      const prev = out[out.length - 1]
      if (prev && prev.trim() !== "" && !/^[A-F]\s*[.、．]\s+/.test(prev.trim())) {
        out.push("")
      }
      out.push(`${stripExamEmphasisAsterisks(trimmed)}  `)
      i += 1
      continue
    }

    // Preserve horizontal rules (`---` / `***`) without stripping asterisks
    if (/^[-*_]{3,}$/.test(trimmed)) {
      out.push(raw)
      i += 1
      continue
    }

    // Clean duplicate `(1 分)`, emphasis asterisks, and ugly `答：____` on question stems & body
    let cleanedLine = stripExamEmphasisAsterisks(raw)
    const leadingPoints = LEADING_REPEAT_SCORE_RE.exec(cleanedLine.trim())?.[2]
    if (sectionPoints > 0 && Number(leadingPoints) === sectionPoints) {
      cleanedLine = cleanedLine
        .trim()
        .replace(LEADING_REPEAT_SCORE_RE, "$1")
        .replace(/^(\d+)\.\s*/, "$1. ")
    }
    cleanedLine = cleanedLine.replace(TRAILING_ANSWER_BLANK_RE, "")
    out.push(cleanedLine)
    i += 1
  }

  return out.join("\n")
}
