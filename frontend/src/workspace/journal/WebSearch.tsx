import { useEffect, useId, useLayoutEffect, useRef, useState } from "react"
import { ChevronDown, Globe, GlobeOff, Info } from "lucide-react"
import type { ProviderConfig, ProviderModelEntry, SearchConfig } from "../settings/providerHubApi"
import type { ProviderName, TurnMode } from "./types"
import "./webSearch.css"

export { WebReferences, safeWebUrl, parseWebCitations, type WebCitation } from "./WebReferences"

export type WebDuration = "off" | "once" | "always"
export type WebConsent = { scope: string; target: string; duration: WebDuration }

export function searchChoice(mode: TurnMode, provider: ProviderName, hub: ProviderConfig | null | undefined,
  model: ProviderModelEntry | null | undefined, slug: string | null, config?: SearchConfig, remote = false, personal = false, permitted = true) {
  const native = provider === "hub" && model?.web_search_mode === "native"
  const modelId = provider === "hub" ? model?.id : slug
  const recipient = provider === "hub" ? hub?.recipient_revision : "responses"
  const label = provider === "hub" ? [hub?.name, modelId].filter(Boolean).join(" · ") : "Codex 订阅 · " + (slug || "默认模型")
  const sources: { target: string; name: string; short: string; detail: string; summary: string; notice: string }[] = []
  if (remote && native && mode !== "sources_only" && recipient && modelId) {
    sources.push({target: "native:" + recipient + ":" + modelId, name: "原生联网", short: "原生", detail: label,
      summary: "本轮需明确授权原生联网", notice: "模型会使用本轮上下文联网，不会切换备用模型。"})
  }
  const allowed = mode !== "sources_only" && provider !== "offline" && !native && recipient && modelId
  if (allowed && !(remote && config?.revision) && provider === "hub" && model?.web_search_mode === "optional" &&
      hub && ["openai_compat", "anthropic", "gemini"].includes(hub.protocol)) {
    sources.push({
      target: "optional:" + recipient + ":" + modelId, name: "模型自带联网", short: "自带", detail: label,
      summary: "模型自带联网，不切换备用",
      notice: "模型可从问题、历史、资料和附件生成查询并转交搜索服务，不切换备用模型。",
    })
  }
  if (allowed && config?.revision && !config.invalid) {
    const service = { tavily: "Tavily", brave: "Brave Search", searxng: "SearXNG" }[config.preset]
    sources.push({
      target: config.revision + ":" + recipient + ":" + modelId, name: "外部搜索 API", short: "外部", detail: service,
      summary: "仅发查询词给 " + service,
      notice: config.endpoint + " 仅接收本轮问题的查询词（最多 160 字），摘录、上下文和附件交给 " + label + "，不切换备用模型。",
    })
  }
  const restricted = personal ? "请在电脑端切换到单机模式，在「默认模型 → 联网搜索」中配置。" : "请联系管理员。"
  const needsConfig = !native && mode !== "sources_only" && (config?.invalid || !config?.revision)
  const reason = !permitted ? "管理员已关闭联网检索。" + restricted :
    native ? label + " 原生联网，无法关闭" + (mode === "sources_only" ? "，仅限资料时不可联网，请切换模型。" : "，不会另查外部服务。") :
    mode === "sources_only" ? "仅限资料时不可联网。需要搜索网页时，请先选择「智能混合」或「自由问答」。" :
    needsConfig ? (config?.invalid ? "搜索配置已失效。" : "尚未配置联网搜索服务。") +
      (remote ? restricted : "请在「默认模型」中设置搜索服务。") : "请先选择可用的回答模型。"
  return { native, permitted, sources: permitted ? sources : [], reason,
    configure: Boolean(permitted && !remote && needsConfig && !sources.length) }
}

export function webSelection(choice: ReturnType<typeof searchChoice>, consent: WebConsent | null, scope: string) {
  const selected = consent?.scope === scope && choice.sources.find(item => item.target === consent.target)
  const duration = selected && consent ? consent.duration : "off"
  return { source: selected || choice.sources[0], duration, enabled: duration !== "off" }
}

const durations = { off: "关闭", once: "仅本轮", always: "常驻开启" } as const

export function WebToggle({ choice, selection, busy, open, onOpen, onChange, singleTurn, onConfigure }: {
  onConfigure?: () => void
  singleTurn?: boolean
  choice: ReturnType<typeof searchChoice>
  selection: ReturnType<typeof webSelection>
  busy: boolean
  open: boolean
  onOpen: (open: boolean) => void
  onChange: (duration: WebDuration, target: string) => void
}) {
  const id = useId()
  const noticeId = id + "-notice"
  const [showNotice, setShowNotice] = useState(false)
  const { duration, source, enabled } = selection
  useEffect(() => { if (!open) setShowNotice(false) }, [open])
  const forced = choice.native && choice.permitted
  const state = forced ? "强制联网" : duration === "always" ? "常驻" : "单轮"
  const label = forced ? "联网 · " + choice.reason : enabled ? "联网 · " + durations[duration] + " · " + source.name :
    "联网 · 关闭" + (!source ? " · " + choice.reason : "")
  const trigger = useRef<HTMLButtonElement>(null)
  const menu = useRef<HTMLElement>(null)
  // The composer itself scrolls. Keep the panel in the theme subtree but escape its clip.
  useLayoutEffect(() => {
    const button = trigger.current
    const panel = menu.current
    if (!open || !button || !panel) return
    panel.showPopover?.()
    const place = () => {
      const rect = button.getBoundingClientRect()
      const card = button.closest(".sn-composer-card")!.getBoundingClientRect()
      const width = Math.min(312, card.width, window.innerWidth - 16)
      panel.style.width = width + "px"
      panel.style.left = Math.max(8, Math.min(card.right - width, Math.max(card.left, rect.left - 8))) + "px"
      panel.style.bottom = window.innerHeight - rect.top + 8 + "px"
      panel.style.maxHeight = Math.max(80, rect.top - 16) + "px"
    }
    place()
    const observer = new ResizeObserver(place)
    observer.observe(button)
    observer.observe(button.closest(".sn-composer-card")!)
    window.addEventListener("resize", place)
    window.addEventListener("scroll", place, true)
    return () => {
      observer.disconnect()
      window.removeEventListener("resize", place)
      window.removeEventListener("scroll", place, true)
      panel.hidePopover?.()
    }
  }, [open])
  return <div className="sn-web-toggle"
    onBlur={event => { if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) onOpen(false) }}
    onKeyDown={event => {
      if (open && event.key === "Escape") {
        event.stopPropagation()
        onOpen(false)
        trigger.current?.focus()
      }
    }}>
    {!choice.permitted ? <>
      <button type="button" className="sn-web-disabled" disabled aria-label="联网检索已禁用"
        title={choice.reason} aria-description={choice.reason}>
        <GlobeOff size={16} aria-hidden="true"/><span>联网已禁用</span>
      </button>
      <button type="button" ref={trigger} className="sn-composer-icon-btn"
        aria-label="查看联网受限原因" title={choice.reason} aria-expanded={open}
        aria-controls={open ? id : undefined} onClick={() => onOpen(!open)}><Info size={16}/></button>
    </> : <button type="button" ref={trigger} data-testid="composer-web-trigger" disabled={busy}
      className={"sn-composer-pill-btn sn-web-pill" + (enabled || forced ? " is-active" : "")}
      data-count={forced || (enabled && duration === "always") ? "∞" : enabled ? "1" : undefined}
      aria-label={label} title={label} aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => onOpen(!open)}>
      <Globe size={15} />
      {enabled || forced ? <span>{enabled && <span className="sn-web-extra">联网 · </span>}{state}
        {enabled && <span className="sn-web-extra"> · {source.short}</span>}</span> : <span>联网</span>}
      <ChevronDown className="sn-web-extra" size={12} />
    </button>}
    {open && <section ref={menu} popover="manual" id={id} className="sn-web-menu" aria-label="联网搜索"
      onMouseDown={event => { if (!(event.target as Element).closest("button")) event.preventDefault() }}>
      <strong>联网搜索</strong>
      {choice.permitted && (!forced || choice.sources.length > 0) && <div className="sn-web-modes">
        {(Object.keys(durations) as WebDuration[]).filter(key => !singleTurn || key !== "always").map(key =>
          <button key={key} type="button" aria-pressed={duration === key} disabled={!source || busy}
            onClick={() => onChange(key, source.target)}>{durations[key]}</button>)}
      </div>}
      {choice.sources.map(item =>
        <button type="button" key={item.target} className="sn-web-source" disabled={busy}
          aria-pressed={source.target === item.target} onClick={() => onChange(item.target === source.target ? duration : "off", item.target)}>
          <span>{item.name}</span><small title={item.detail}>{item.detail}</small>
        </button>)}
      {source ? <div className="sn-web-footer">
        <div className="sn-web-summary-row">
          <span className="sn-web-summary" title={source.summary}>{source.summary}</span>
          <button type="button" className="sn-web-detail-btn"
            aria-expanded={showNotice} aria-controls={showNotice ? noticeId : undefined}
            onClick={() => setShowNotice(current => !current)}>
            {showNotice ? "收起" : "详情"}
          </button>
        </div>
        {showNotice && <p id={noticeId} className="sn-web-notice">{source.notice}</p>}
      </div> : <>
        <p>{choice.reason}</p>
        {choice.configure && onConfigure && <button type="button" className="sn-journal-link-action"
          onClick={() => { onOpen(false); onConfigure() }}>前往默认模型 → 联网搜索</button>}
      </>}
    </section>}
  </div>
}
