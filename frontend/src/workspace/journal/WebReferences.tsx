import { createContext, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react"
import { ArrowUpRight, ChevronDown, Globe } from "lucide-react"

export interface WebCitation {
  citation_id: string
  title: string
  domain: string
  snippet: string
  url: string
}

export function safeWebUrl(raw: unknown): URL | null {
  if (typeof raw !== "string" || !/^https?:\/\/[^/?#]/i.test(raw) || raw.length > 2048 ||
      /[\s\x00-\x1f\x7f\\<>"\u202a-\u202e\u2066-\u2069]/u.test(raw) ||
      /^https?:\/\/[^/?#]*@/i.test(raw)) return null
  try {
    const url = new URL(raw)
    return url.hostname && url.port !== "0" && !url.username && !url.password ? url : null
  } catch {
    return null
  }
}

// The service supplies up to eight. Keep the display bounded even for imported snapshots.
export function parseWebCitations(raw: unknown): WebCitation[] {
  if (!Array.isArray(raw)) return []
  const valid: WebCitation[] = []
  for (const item of raw.slice(0, 10)) {
    if (!item || typeof item !== "object" || typeof item.citation_id !== "string" ||
        !/^W(?:[1-9]|10)$/.test(item.citation_id) || typeof item.title !== "string" ||
        !item.title.trim() || item.title.length > 160) continue
    const snippet = item.snippet ?? ""
    if (typeof snippet !== "string" || snippet.length > 500) continue
    const url = safeWebUrl(item.url)
    const domain = url?.hostname.replace(/\.$/, "")
    if (!domain || domain !== item.domain || domain.length > 253 ||
        !domain.split(".").every(label => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label))) continue
    valid.push({ citation_id: item.citation_id, title: item.title, domain, url: item.url, snippet })
  }
  // A repeated ID has no unambiguous destination. Repeated domains are fine.
  return valid.filter(ref => valid.filter(other => other.citation_id === ref.citation_id).length === 1)
}

type WebTargets = { refs: WebCitation[]; panelId: string; reveal: (id: string) => void }
export const WebReferenceContext = createContext<WebTargets | null>(null)

// Only move the thread. Scrolling all ancestors can displace the tab toolbar.
function scrollToReference(node: HTMLElement, center: boolean) {
  const box = node.closest(".sn-journal-messages-wrap")
  if (!box) return
  const rect = node.getBoundingClientRect()
  const viewport = box.getBoundingClientRect()
  const top = rect.top - viewport.top - 12
  const bottom = rect.bottom - viewport.bottom + 12
  const distance = center && rect.height < viewport.height
    ? (top + bottom) / 2 : top < 0 ? top : Math.min(top, Math.max(0, bottom))
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches
  box.scrollBy({ top: distance, behavior: reduced ? "instant" : "smooth" })
}

function SiteMark({ domain }: { domain: string }) {
  const name = domain.replace(/^www\./, "")
  let hash = 0
  for (const char of name) hash = (hash * 31 + char.charCodeAt(0)) % 360
  return <span className="sn-web-mark" aria-hidden="true"
    style={{ backgroundColor: 'hsl(' + hash + ' 53% 37%)' }}>{name.charAt(0).toUpperCase()}</span>
}

export function WebReferences({ items, requested, children }: {
  items: unknown; requested?: boolean; children?: ReactNode
}) {
  const refs = parseWebCitations(items)
  if (!refs.length) return <>{children}{requested &&
    <small>模型未返回可核验的网页来源，无法确认实际检索情况。</small>}</>
  return <ReferencePanel refs={refs}>{children}</ReferencePanel>
}

function ReferencePanel({ refs, children }: { refs: WebCitation[]; children?: ReactNode }) {
  const panelId = useId()
  const section = useRef<HTMLElement>(null)
  const toggle = useRef<HTMLButtonElement>(null)
  const [limit, setLimit] = useState(4)
  const [selection, setSelection] = useState<{ id?: string } | null>(null)
  const expanded = selection !== null
  const sites = new Set(refs.map(ref => ref.domain)).size
  const remaining = refs.length - limit
  useLayoutEffect(() => {
    const node = section.current!
    const size = () => setLimit(node.clientWidth >= 680 ? 7 : node.clientWidth >= 460 ? 6 : 4)
    size()
    const observer = new ResizeObserver(size)
    observer.observe(node)
    return () => observer.disconnect()
  }, [])

  useLayoutEffect(() => {
    if (!selection) return
    const target = section.current?.querySelector<HTMLElement>(
      selection.id ? '[data-web-id="' + selection.id + '"]' : "[data-web-id]")
    if (!target) return
    if (selection.id) target.focus({ preventScroll: true })
    scrollToReference(target, !!selection.id)
  }, [selection])

  function reveal(id: string) { setSelection({ id }) }
  function collapse() {
    setSelection(null)
    toggle.current?.focus({ preventScroll: true })
    if (toggle.current) scrollToReference(toggle.current, false)
  }
  return <>
    <WebReferenceContext.Provider value={{ refs, panelId, reveal }}>{children}</WebReferenceContext.Provider>
    <section className="sn-web-refs" ref={section} aria-label="网页参考"
      onKeyDown={event => {
        if (expanded && event.key === "Escape") {
          event.stopPropagation()
          collapse()
        }
      }}>
      <div className="sn-web-heading">
        <button type="button" ref={toggle} aria-expanded={expanded} aria-controls={panelId}
          onClick={() => expanded ? collapse() : setSelection({})}>
          <Globe size={16} aria-hidden="true" />
          已搜索 {sites} 个网站{sites !== refs.length && " · " + refs.length + " 项"}
          <ChevronDown size={15} aria-hidden="true" />
        </button>
        <small>外部摘录，请核实</small>
      </div>
      <div className="sn-web-flow">
        {refs.slice(0, limit).map(ref =>
          <button type="button" key={ref.citation_id} className="sn-web-chip"
            title={'[' + ref.citation_id + '] ' + ref.title + ' · ' + ref.domain}
            aria-label={'查看 ' + ref.citation_id + ' ' + ref.domain + ' ' + ref.title}
            aria-controls={panelId} onClick={() => reveal(ref.citation_id)}>
            <SiteMark domain={ref.domain} /><span>{ref.domain}</span>
          </button>)}
        {remaining > 0 && !expanded &&
          <button type="button" className="sn-web-chip sn-web-more" aria-controls={panelId} aria-expanded={false}
            onClick={() => reveal(refs[limit].citation_id)}>
            <span className="sn-web-stack">{refs.slice(limit, limit + 2).map(ref =>
              <SiteMark key={ref.citation_id} domain={ref.domain} />)}</span>
            还有 {remaining} 项
          </button>}
      </div>
      <div id={panelId} className="sn-web-details" hidden={!expanded}>
        {expanded && refs.map(ref =>
          <div key={ref.citation_id} tabIndex={-1} data-web-id={ref.citation_id}
            className={selection.id === ref.citation_id ? "is-target" : undefined}>
            <button type="button" title={"打开 " + ref.url}
              onClick={() => window.open(ref.url, "_blank", "noopener,noreferrer")}>
              [{ref.citation_id}] {ref.title} <span>{ref.domain} <ArrowUpRight size={13} aria-label="在新窗口打开" /></span>
            </button>
            {ref.snippet && <p>{ref.snippet}</p>}
          </div>)}
      </div>
    </section>
  </>
}
