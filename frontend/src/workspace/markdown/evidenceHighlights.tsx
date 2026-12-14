import type { ReactNode } from "react"

const QUESTION_CUES = /(?:请问|请解释|请说明|请列出|什么是|什么叫|是什么意思|是怎么回事|是什么|为什么|怎么样|怎么|如何|能否|有何|哪些|有什么关系|有什么|它和|以及|之间|分别|比较|区别|定义|举例|一下|资料里|文中|讲义里)/g
const ENGLISH_STOP_WORDS = new Set(
  "the a an is are was were be what how why of in by for and or to can could does do it this that these those explain show compare between".split(" "),
)
const HAN_TERM = /^[\p{Script=Han}]{2,28}$/u
const TERM_PARTS = /[\p{Script=Han}]{2,}|[A-Za-z][A-Za-z0-9_+.-]{1,47}/gu
const WORD_EDGE = "[\\p{Script=Latin}\\p{N}_]"
const segmenter = typeof Intl.Segmenter === "function"
  ? new Intl.Segmenter("zh", { granularity: "word" })
  : null

/** Produce bounded query terms. Display still requires an actual match in the excerpt. */
export function evidenceTerms(question: string): string[] {
  const terms = new Set<string>()
  const phrases = question.slice(0, 1000).replace(QUESTION_CUES, " ").match(TERM_PARTS) ?? []
  for (const phrase of phrases) {
    if (terms.size >= 24) break
    if (!/\p{Script=Han}/u.test(phrase)) {
      const term = phrase.replace(/[.-]+$/, "").toLowerCase()
      if (term.length >= 2 && !ENGLISH_STOP_WORDS.has(term)) terms.add(term)
      continue
    }
    if (HAN_TERM.test(phrase)) terms.add(phrase)
    if (segmenter) {
      const words = Array.from(segmenter.segment(phrase), ({ segment }) => segment)
      for (const word of words) {
        if (terms.size >= 24) break
        if (HAN_TERM.test(word)) terms.add(word)
      }
    }
  }
  return [...terms].sort((a, b) => b.length - a.length)
}

export function highlightEvidenceText(
  text: string,
  terms: readonly string[] = [],
): ReactNode {
  if (terms.length === 0 || !text) return text
  const patterns = terms.map((term) => {
    const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    return HAN_TERM.test(term)
      ? escaped
      : "(?<!" + WORD_EDGE + ")" + escaped + "(?!" + WORD_EDGE + ")"
  })
  const matches = text.matchAll(new RegExp(patterns.join("|"), "giu"))
  const parts: ReactNode[] = []
  let cursor = 0
  for (const match of matches) {
    const start = match.index
    if (start > cursor) parts.push(text.slice(cursor, start))
    parts.push(<mark className="sn-evidence-match" key={start}>{match[0]}</mark>)
    cursor = start + match[0].length
  }
  if (cursor === 0) return text
  if (cursor < text.length) parts.push(text.slice(cursor))
  return parts
}
