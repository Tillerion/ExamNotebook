// Keep in sync with exam_blocks._OPTION. Only unlabeled sets use array positions.
const choiceMark = /^[^\S\r\n]*(?:[-*+•][^\S\r\n]+)?(?<outer>\*{1,2}|_{1,2})?(?:(?<paren>[（(])[^\S\r\n]*(?<inner>\*{1,2}|_{1,2})?)?(?<label>[A-FＡ-Ｆ])(?<close>\*{1,2}|_{1,2})?[^\S\r\n]*[.、．:：）)]/i

function choiceParts(raw: string) {
  const value = raw.trim()
  if (value.split("\n").slice(1).some(line => choiceMark.test(line))) return { letter: undefined, text: "" }
  const prefix = choiceMark.exec(value)
  if (!prefix?.groups) return { letter: undefined, text: value }
  let text = value.slice(prefix[0].length).trim()
  const { outer, inner, close, label, paren } = prefix.groups
  if (paren && !/[）)]$/.test(prefix[0])) return { letter: undefined, text: "" }
  const wrapper = outer || inner
  if ((outer && inner) || (close && close !== wrapper)) return { letter: undefined, text: "" }
  if (wrapper && !close) {
    if (text.startsWith(wrapper)) text = text.slice(wrapper.length).trim()
    else if (text.endsWith(wrapper)) text = wrapper + text
    else text = ""
  }
  return { letter: label.normalize("NFKC").toUpperCase(), text }
}

function choiceBody(text: string) {
  const wrapper = ["**", "__", "*", "_"].find(w => text.startsWith(w) && text.endsWith(w))
  return wrapper ? text.slice(wrapper.length, -wrapper.length).trim() : text
}

export function choiceOptions(options: string[]) {
  const parts = options.map(choiceParts)
  const labels = parts.map(o => o.letter).filter(Boolean)
  if (labels.length && (labels.length !== parts.length || new Set(labels).size !== parts.length)) return []
  const bodies = parts.map(o => choiceBody(o.text).replace(/\s+/g, ""))
  if (new Set(bodies.filter(Boolean)).size !== parts.length) return []
  return parts.map(({ letter, text }, i) => ({ letter: letter ?? String.fromCharCode(65 + i), text }))
}

// v1 drafts used the displayed position for decorated labels. Recover only unique matches.
export function restoreChoiceDraft(options: string[], draft: unknown) {
  const old = options.map((o, i) => /^\s*([A-F])\s*[.、．:：）)]/i.exec(o)?.[1].toUpperCase() ?? String.fromCharCode(65 + i))
  const choices = choiceOptions(options)
  const restored: string[] = []
  for (const key of Array.isArray(draft) ? draft : [draft]) {
    const i = old.indexOf(key)
    if (!choices[i] || old.lastIndexOf(key) !== i) return undefined
    restored.push(choices[i].letter)
  }
  return Array.isArray(draft) ? restored : restored[0]
}

export function bookAnswerIndex(options: string[], answer: string, kind: string): number {
  const key = String(answer ?? "").trim()
  if (!key) return -1
  const { letter, text: body } = /^[A-FＡ-Ｆ]$/i.test(key)
    ? { letter: key.normalize("NFKC").toUpperCase(), text: "" } : choiceParts(key)
  const truth = (s: string) => /^(正确|对|是|true|t|yes|√|1)$/i.test(s) ? true
    : /^(错误|错|否|false|f|no|×|0)$/i.test(s) ? false : undefined
  const choices = choiceOptions(options).map(o => ({ ...o, text: choiceBody(o.text) }))
  if (letter && !body && choices.some(o => o.text.normalize("NFKC").toUpperCase() === letter && o.letter !== letter)) return -1
  const matches = choices.map(o => {
    if (letter) return o.letter === letter && (!body || o.text === choiceBody(body))
    if (kind === "true_false" && truth(key) !== undefined) return truth(key) === truth(o.text)
    return o.text === choiceBody(key)
  })
  return matches.filter(Boolean).length === 1 ? matches.indexOf(true) : -1
}
