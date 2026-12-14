import type { ProviderConfig, ProviderModelEntry, SearchConfig } from "../settings/providerHubApi"
import type { ProviderName, TurnMode } from "./types"
import "./webSearch.css"

export interface WebCitation {
  citation_id: string
  title: string
  domain: string
  snippet: string
  url: string
}

export function safeWebUrl(raw: unknown): URL | null {
  if (typeof raw !== "string" || !/^https?:\/\//i.test(raw) || raw.length > 2048 ||
      /[\s\x00-\x1f\x7f\\<>"\u202a-\u202e\u2066-\u2069]/u.test(raw)) return null
  try {
    const url = new URL(raw)
    return url.hostname && !url.username && !url.password ? url : null
  } catch {
    return null
  }
}

export function parseWebCitations(raw: unknown): WebCitation[] {
  if (!Array.isArray(raw)) return []
  return raw.slice(0, 8).filter((item): item is WebCitation => {
    if (!item || typeof item !== "object" || typeof item.citation_id !== "string" ||
        !/^W[1-8]$/.test(item.citation_id) || typeof item.title !== "string" ||
        typeof item.snippet !== "string" || item.snippet.length > 500 || item.title.length > 160) return false
    const url = safeWebUrl(item.url)
    return !!url && url.hostname.replace(/\.$/, "") === item.domain
  })
}

export function WebReferences({ items, requested }: { items: unknown; requested?: boolean }) {
  const refs = parseWebCitations(items)
  if (!refs.length) return requested ? <small>模型未返回可核验的网页来源，无法确认实际检索情况。</small> : null
  return <section className="sn-web-refs" aria-label="网页参考">
    <strong>网页参考 · 外部摘录，请核实</strong>
    {refs.map(ref => <div key={ref.citation_id}>
      <a href={ref.url} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">
        [{ref.citation_id}] {ref.title} · {ref.domain} ↗
      </a>
      {ref.snippet && <p>{ref.snippet}</p>}
    </div>)}
  </section>
}

export function searchChoice(mode: TurnMode, provider: ProviderName, hub: ProviderConfig | null | undefined,
  model: ProviderModelEntry | null | undefined, slug: string | null, config?: SearchConfig) {
  const native = provider === "hub" && model?.web_search_mode === "native"
  const modelId = provider === "hub" ? model?.id : slug
  const recipient = provider === "hub" ? hub?.recipient_revision : "responses"
  const label = provider === "hub" ? [hub?.name, modelId].filter(Boolean).join(" · ") : "Codex 订阅 · " + (slug || "默认模型")
  const optional = provider === "hub" && model?.web_search_mode === "optional" && hub?.protocol !== "local_cli"
  const available = mode !== "sources_only" && provider !== "offline" && recipient && modelId && !config?.invalid &&
    (config?.revision || optional)
  const target = available ? [config?.revision || "optional", recipient, modelId || ""].join(":") : null
  const reason = mode === "sources_only" ? "仅限资料时不可联网" :
    config?.invalid ? "搜索配置已失效，请到设置中重新配置" :
    config?.revision && !modelId ? "请先明确选择回答模型" :
    native && !config?.revision ? "" : "请到设置 → 模型与厂商 → 默认模型添加搜索服务"
  const notice = config?.revision ?
    ({ tavily: "Tavily", brave: "Brave Search", searxng: "SearXNG" })[config.preset] + "（" + config.endpoint + "）仅接收从本轮问题提取的查询词（最多 160 字），请勿在问题中填写隐私。网页摘录将发给 " + label + "。" :
    label + " 将收到联网参数，可能根据上下文生成查询并转交搜索服务。"
  return { native, target, reason, notice, label }
}

export function WebToggle({ choice, checked, busy, onChange }: {
  choice: ReturnType<typeof searchChoice>
  checked: boolean
  busy: boolean
  onChange: (checked: boolean) => void
}) {
  return <div className="sn-web-toggle">
    <label><input type="checkbox" checked={checked} disabled={busy || !choice.target}
      onChange={e => onChange(e.target.checked)} />{choice.native ? "另查网页" : "本轮联网"}</label>
    {choice.native && <strong role="status">{choice.label} 原生联网，无法关闭。仅限资料请换模型。</strong>}
    {!choice.target && <span>{choice.reason}</span>}
    {(checked || choice.native) && <span>{checked && choice.notice} 回答模型接收问题、适用历史及本轮资料与附件，不切换备用模型。</span>}
  </div>
}
