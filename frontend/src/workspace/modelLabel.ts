import {formatReasoningEffortLabel} from "./efforts"

// Only strip known vendor labels followed by a colon. Colons inside model IDs carry meaning.
export function modelLabel(name: string) {
  return name.replace(/^(?:(?:Google|Anthropic|OpenAI|DeepSeek|Meta(?: AI)?|xAI|Qwen|Zhipu(?: AI)?|Alibaba|Mistral(?: AI)?|Moonshot(?: AI)?|Microsoft|Amazon|Cohere|智谱|阿里云)\s*[:：]\s*)+(?=\S)/i, "")
}

export function composerModelLabel(name: string, effort?: string | null) {
  const label = modelLabel(name)
  return !effort || /^(auto|default)$/i.test(effort.trim())
    ? label
    : label + " · " + formatReasoningEffortLabel(effort)
}
