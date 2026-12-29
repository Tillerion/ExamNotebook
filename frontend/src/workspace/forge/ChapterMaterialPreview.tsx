import { useState } from "react"
import { Button } from "../../components/ui/button"
import { previewChapter, type ChapterPreview, type ForgeModelSelection, type PreviewPassage } from "./forgeApi"

function Passages({ items, prefix }: { items: PreviewPassage[]; prefix: string }) {
  return <ol style={{ maxHeight: "32vh", overflowY: "auto" }} tabIndex={0}>
    {items.map((item, i) => <li key={i} style={{ marginBottom: 8 }}>
      <strong>{prefix}{i + 1} · {item.filename} · v{item.version} · {item.location}</strong>
      {item.length && <span> · 已截短（原段 {item.length} 字）{item.fixed && " · 锁定保留"}</span>}
      <p style={{ whiteSpace: "pre-wrap" }}>{item.excerpt}</p>
    </li>)}
  </ol>
}

export function ChapterMaterialPreview({ notebook, book, chapter, selection }: {
  notebook: string
  book: string
  chapter: string
  selection: ForgeModelSelection & { source_ids?: string[] }
}) {
  const [data, setData] = useState<ChapterPreview>()
  const [busy, setBusy] = useState(false)
  const [agree, setAgree] = useState(false)
  const [error, setError] = useState("")

  async function run(ticket?: string, confirmed = false, expanded = false) {
    setBusy(true)
    setError("")
    setAgree(false)
    if (!ticket) setData(undefined)
    try {
      setData(await previewChapter(notebook, book, chapter, selection, ticket, confirmed, expanded))
    } catch (e) {
      setData(undefined)
      setError(e instanceof Error ? e.message : "预览失败，请重新核对本章资料。")
    } finally {
      setBusy(false)
    }
  }

  const items = [...(data?.sources ?? []), ...(data?.extra ?? [])]
  const count = data?.sources.length ?? 0
  const tag = (i: number) => i < count ? "S" + (i + 1) : "候" + (i - count + 1)
  const pages = (indices: number[]) => indices.map(i =>
    tag(i) + " · " + items[i].filename + " " + items[i].location).join("；") || "无"

  return <section aria-label="本章选材预览" style={{ overflowWrap: "anywhere" }}>
    <Button size="sm" variant="outline" disabled={busy || selection.source_ids?.length === 0}
      onClick={() => void run()}>{busy ? "处理中…" : "预览本章取材"}</Button>
    {error && <p role="alert">{error}</p>}
    {data && <>
      <p><strong>《{data.title}》基线已选 {count} 段</strong> · 上限 {data.max_chunks} 段、{data.max_chars} 字符</p>
      <p>每段显示前 120 字以内，不会编写或修改教材。</p>
      {data.gaps.map((gap, i) => <p key={i}>待核对 · {gap}</p>)}
      {!count && <p>没有可用的资料摘录。</p>}
      <Passages items={data.sources} prefix="S" />
      {data.can_expand && !data.extra && !data.warning && <>
        <p>当前仅列基线入选段。可先在本机查看同批文件的章内筛选前候选，合计最多 80 段。</p>
        <Button size="sm" variant="outline" disabled={busy}
          onClick={() => void run(undefined, false, true)}>查看扩展候选（暂不发送）</Button>
      </>}
      {data.extra && <>
        <p><strong>额外候选 · 基线未选 {data.extra.length} 段</strong></p>
        <p>来自同批文件的章内筛选前排序，可能不相关。跳过重复正文和可能拆开的连续段。</p>
        <Passages items={data.extra} prefix="候" />
      </>}
      {data.recipient && data.ticket && <>
        <p>{data.extra ? "扩展对照会额外发送全部候选短摘录，按原段长度模拟取舍，可能丢失原页。" :
          "仅比较已选段顺序，不发送其他候选。"}请先核对本机服务及其数据处理方式。</p>
        <p>接收方 <code>{data.recipient.url}</code> · 模型 <code>{data.recipient.model}</code></p>
        <label><input type="checkbox" checked={agree} disabled={busy}
          onChange={e => setAgree(e.target.checked)} /> 我同意本次发送章题《{data.title}》、已选 {count} 条
          {data.extra && "和额外 " + data.extra.length + " 条候选"}，共 {items.length} 条上述摘录，不附文件名、页码或密钥。</label>
        <div className="sn-book-outline-actions">
          <Button size="sm" disabled={busy || !agree} onClick={() => void run(data.ticket, true, !!data.extra)}>仅发送这一次并比较</Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void run(data.ticket, false, !!data.extra)}>取消重排</Button>
        </div>
      </>}
      {data.cancelled && <p role="status">已取消，未发送。再次对照请重新预览。</p>}
      {data.warning && <p role="alert">{data.warning}</p>}
      {data.order && <div role="status">
        <p>同一批入选页，仅比较顺序 · 新增 0 页，移除 0 页</p>
        <p>原顺序 {data.sources.map((_, i) => tag(i)).join(" → ")}</p>
        <p>重排后 {data.order.map(tag).join(" → ")}</p>
      </div>}
      {data.comparison && <div role="status">
        <p><strong>同预算模拟入选 {data.comparison.selected.length} 段</strong> · {data.comparison.selected.map(tag).join("、")}</p>
        <p>新增页或位置 · {pages(data.comparison.gained)}</p>
        <p>失去页或位置 · {pages(data.comparison.lost)}</p>
        <p>按文件和定位去重。保留锁定段，沿用原文件配额，空位也可纳入候选。变化不代表质量提升，不应用到编章。</p>
      </div>}
    </>}
  </section>
}
