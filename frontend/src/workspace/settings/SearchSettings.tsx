import { canSearch, remote, subscribe } from "../../cloud/client"
import { useState, useSyncExternalStore } from "react"
import { SelectDropdown, type SelectDropdownOption } from "../components"
import { updateSearch, type SearchConfig } from "./providerHubApi"

const presets = {
  tavily: ["Tavily", "https://api.tavily.com/search"],
  brave: ["Brave Search", "https://api.search.brave.com/res/v1/web/search"],
  searxng: ["SearXNG / 兼容 JSON", "http://127.0.0.1:8080/search"],
}

const SEARCH_PRESET_OPTIONS: readonly SelectDropdownOption<"" | keyof typeof presets>[] = [
  { value: "", label: "请选择搜索服务", disabled: true },
  { value: "tavily", label: "Tavily", description: "专为 AI 问答优化的摘要检索" },
  { value: "brave", label: "Brave Search", description: "独立网页索引，API 稳定" },
  { value: "searxng", label: "SearXNG / 兼容 JSON", description: "适合自托管聚合搜索实例" },
]

function savedForm(saved?: SearchConfig) {
  return {
    revision: saved?.invalid ? "invalid" : saved?.revision ?? "",
    preset: saved?.preset,
    endpoint: saved?.endpoint ?? "",
    key: "",
    allow: saved?.allow?.join(", ") ?? "",
    deny: saved?.deny?.join(", ") ?? "",
    count: saved?.count ?? 5,
  }
}

type SearchForm = ReturnType<typeof savedForm>

export function SearchSettings({ saved, onSaved }: {
  saved?: SearchConfig
  onSaved: (config?: SearchConfig) => void
}) {
  // 空闲时直接显示服务端回执。只有未保存的编辑才保留本地副本及其原始版本。
  const allowed = useSyncExternalStore(subscribe, canSearch, canSearch)
  const current = savedForm(saved)
  const [draft, setDraft] = useState<SearchForm | null>(null)
  const form = draft ?? current
  const { preset, endpoint, key, allow, deny, count, revision } = form
  const conflict = revision !== current.revision
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState<{ revision: string; text: string }>()
  const split = (s: string) => s.split(/[,，\s]+/).filter(Boolean)
  const same = !conflict && preset === saved?.preset && endpoint === saved?.endpoint

  function edit(change: Partial<SearchForm>) {
    const next = { ...form, ...change }
    const fields = Object.keys(current) as (keyof SearchForm)[]
    setDraft(fields.every(field => next[field] === current[field]) ? null : next)
    setStatus(undefined)
  }

  async function act(action: "save" | "test" | "clear") {
    if (!canSearch()) return
    if (conflict) return
    setBusy(true)
    setStatus(undefined)
    try {
      let config: SearchConfig | undefined
      if (action === "save") {
        if (!preset) return
        config = await updateSearch(action, revision, {
          preset, endpoint, count, allow: split(allow), deny: split(deny),
          ...(key ? { api_key: key } : {}),
        })
      } else {
        await updateSearch(action, revision)
        if (action === "test") {
          setStatus({ revision, text: "连接正常，已收到搜索响应。" })
          return
        }
      }
      onSaved(config)
      setDraft(null)
      setStatus({ revision: config?.revision ?? "", text: config ? "已保存" : "已移除" })
    } catch (err) {
      setStatus({ revision, text: err instanceof Error ? err.message : "操作失败，请重试。" })
    } finally {
      setBusy(false)
    }
  }

  if (!allowed) return <div className="sn-v2-slot-group" data-slot="web_search">
    <h4>联网搜索</h4>
    <span role="status">管理员已关闭联网检索和连接测试。</span>
    <button type="button" className="sn-v2-btn" disabled>测试连接</button>
  </div>
  return <div className="sn-v2-slot-group" data-slot="web_search">
    <div className="sn-v2-slot-group-head">
      <h4>联网搜索</h4>
      <p>{remote ? "每轮从对话底栏授权。配置外部搜索后优先使用该服务。" : "从对话底栏「联网」选择仅本轮或常驻，默认优先模型自带。"}外部服务只接收查询词，黑名单优先。</p>
    </div>
    {saved?.invalid && !draft ? <p>配置已失效，请先移除再重新配置。</p> :
      <div className="sn-v2-form">
        <div className="sn-v2-field"><span>搜索服务</span>
          <SelectDropdown<"" | keyof typeof presets>
            ariaLabel="搜索服务"
            triggerTestId="search-preset-select"
            width="full"
            disabled={busy}
            options={SEARCH_PRESET_OPTIONS}
            value={(preset ?? "") as "" | keyof typeof presets}
            onChange={(val) => {
              if (!val) return
              edit({ preset: val, endpoint: remote && val === "searxng" ? "" : presets[val][1], key: "" })
            }}
          />
        </div>
        <label className="sn-v2-field"><span>搜索端点（完整 URL）</span>
          <input disabled={busy} value={endpoint} onChange={e => edit({ endpoint: e.target.value, key: "" })} />
        </label>
        <label className="sn-v2-field"><span>搜索密钥{preset === "searxng" && "（可选）"}</span>
          <input disabled={busy} type="password" autoComplete="new-password" value={key}
            placeholder={same && saved?.has_key ? "已加密，留空保持" : "API Key"} onChange={e => edit({ key: e.target.value })} />
        </label>
        <label className="sn-v2-field"><span>每轮结果数（1–8，摘要最多 500 字）</span>
          <input type="number" min={1} max={8} disabled={busy} value={count || ""} onChange={e => edit({ count: Number(e.target.value) })} />
        </label>
        <label className="sn-v2-field"><span>域名白名单</span>
          <input disabled={busy} value={allow} placeholder="留空不限，逗号分隔" onChange={e => edit({ allow: e.target.value })} />
        </label>
        <label className="sn-v2-field"><span>域名黑名单</span>
          <input disabled={busy} value={deny} placeholder="含子域名，逗号分隔" onChange={e => edit({ deny: e.target.value })} />
        </label>
      </div>}
    <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
      <button type="button" className="sn-v2-btn is-primary" disabled={busy || !draft || !preset || conflict || saved?.invalid || !Number.isInteger(count) || count < 1 || count > 8}
        onClick={() => void act("save")}>保存搜索配置</button>
      <button type="button" className="sn-v2-btn" disabled={!allowed || busy || !!draft || !saved?.revision || saved.invalid}
        onClick={() => void act("test")}>测试连接</button>
      {(saved?.revision || saved?.invalid) && <button type="button" className="sn-v2-btn is-danger" disabled={busy || conflict}
        onClick={() => void act("clear")}>移除搜索配置</button>}
      {conflict && <button type="button" className="sn-v2-btn" disabled={busy}
        onClick={() => setDraft(null)}>放弃草稿并载入最新配置</button>}
      <small role="status">{busy ? "处理中…" : conflict ? "配置已在别处更新，已保留当前草稿。" :
        status?.revision === revision ? status.text : "保存后可测试，将发送查询词 ExamNotebook。"}</small>
    </div>
  </div>
}
