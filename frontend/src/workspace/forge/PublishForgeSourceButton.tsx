import { Choice } from "./../Choice"
import { useEffect, useState } from "react"
import { BookPlus } from "lucide-react"
import { Button } from "../../components/ui/button"
import { dispatchSourcesUpdated, upsertCachedSource } from "../sources/sourceCache"
import { listSources } from "../sources/sourcesApi"
import type { SourceItem } from "../sources/types"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { fetchFlashcardDeck, fetchForgeFeed, publishForgeSource, type FlashcardItem, type ForgeSourceSelection } from "./forgeApi"

export function forgeSourceStatus(source: SourceItem) {
  if (source.index_status === "ready") return "已加入来源，可引用"
  if (source.index_status === "failed") return "已加入来源，索引失败。可在来源菜单重试索引。"
  if (source.index_status === "no_text") return "已加入来源，暂未提取到可引用的文字。"
  return "已加入来源，正在建立索引"
}

export function PublishForgeSourceDialog({
  notebookId, initialSelection, title, onClose, onOpenSource, onPublished,
}: {
  notebookId: string
  initialSelection: ForgeSourceSelection
  title?: string
  onClose: () => void
  onOpenSource?: (sourceId: string) => void
  onPublished?: (notice: string) => void
}) {
  const [selection, setSelection] = useState(initialSelection)
  const [cards, setCards] = useState<FlashcardItem[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const [published, setPublished] = useState<SourceItem | null>(null)
  const flashcards = selection.kind === "flashcards"
  const sourceId = published?.id
  const indexStatus = published?.index_status

  useEffect(() => {
    if (!flashcards) return
    let active = true
    void fetchFlashcardDeck(notebookId).then((deck) => {
      if (!active) return
      setCards(deck.cards)
      const validIds = new Set(deck.cards.map((card) => card.id))
      setSelection((previous) => previous.kind === "flashcards"
        ? { kind: "flashcards", card_ids: previous.card_ids.filter((id) => validIds.has(id)) }
        : previous)
    }).catch(() => { if (active) setError("无法读取闪卡，请重新打开后重试。") })
    return () => { active = false }
  }, [flashcards, notebookId])

  useEffect(() => {
    if (!sourceId || indexStatus === "ready" || indexStatus === "failed" || indexStatus === "no_text") return
    const abort = new AbortController()
    const timer = window.setInterval(() => {
      void listSources(notebookId, abort.signal).then((items) => {
        if (abort.signal.aborted) return
        const match = items.find((item) => item.id === sourceId)
        if (match) setPublished(match)
      }).catch(() => {})
    }, 1000)
    return () => { abort.abort(); window.clearInterval(timer) }
  }, [notebookId, sourceId, indexStatus])

  async function publish() {
    setBusy(true)
    setError("")
    try {
      const source = await publishForgeSource(notebookId, selection)
      setPublished(source)
      upsertCachedSource(notebookId, source)
      dispatchSourcesUpdated(notebookId)
      onPublished?.(forgeSourceStatus(source))
    } catch (err) {
      setError(err instanceof Error ? err.message : "加入来源失败")
    } finally {
      setBusy(false)
    }
  }

  async function refreshVersion() {
    if (selection.kind === "flashcards") return
    setBusy(true)
    setError("")
    try {
      const entry = (await fetchForgeFeed(notebookId)).find((item) => item.id === selection.asset_id)
      if (!entry?.revision) throw new Error("无法找到这份成果，请返回成果列表后重试。")
      setSelection({ ...selection, revision: entry.revision })
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新版本失败")
    } finally {
      setBusy(false)
    }
  }

  return (
    <ForgeActionDialog title="加入来源" onClose={onClose}>
      {published ? (
        <>
          <p role="status">{forgeSourceStatus(published)}</p>
          <p>{published.filename}</p>
        </>
      ) : (
        <>
          {title && <p>{title}</p>}
          {selection.kind === "flashcards" ? (
            <fieldset disabled={busy} className="sn-forge-action-cards">
              <legend>已选 {selection.card_ids.length} / {cards?.length ?? 0} 张</legend>
              {!cards && !error && <p role="status">正在读取闪卡…</p>}
              {cards?.map((card) => (
                <label key={card.id}>
                  <input type="checkbox" checked={selection.card_ids.includes(card.id)}
                    disabled={selection.card_ids.length >= 200 && !selection.card_ids.includes(card.id)}
                    onChange={(event) => {
                      const checked = event.currentTarget.checked
                      setSelection((previous) => previous.kind !== "flashcards" ? previous : {
                        kind: "flashcards",
                        card_ids: checked ? [...previous.card_ids, card.id] : previous.card_ids.filter((id) => id !== card.id),
                      })
                    }} />
                  <span>{card.front}</span>
                </label>
              ))}
            </fieldset>
          ) : (
            <>
              <p>发布版本 v{selection.revision}</p>
              {selection.kind === "exam_paper" && (
                <label className="sn-forge-action-choice">
                  <span>试卷内容</span>
                  <Choice value={selection.exam_mode ?? "student"} disabled={busy}
                    onChange={(event) => setSelection({ ...selection, exam_mode: event.target.value === "teacher" ? "teacher" : "student" })}>
                    <option value="student">学生卷（不含答案）</option>
                    <option value="teacher">完整版（含答案与解析）</option>
                  </Choice>
                </label>
              )}
            </>
          )}
        </>
      )}
      {error && <p role="alert">{error}</p>}
      <div className="sn-forge-action-buttons">
        <Button type="button" variant="outline" onClick={onClose}>{published ? "关闭" : "取消"}</Button>
        {error && !flashcards && <Button type="button" variant="outline" disabled={busy} onClick={() => void refreshVersion()}>刷新成果版本</Button>}
        {published && onOpenSource && <Button type="button" onClick={() => { onOpenSource(published.id); onClose() }}>打开来源</Button>}
        {!published && <Button type="button" disabled={busy || (selection.kind === "flashcards" && (!cards || !selection.card_ids.length))}
          onClick={() => void publish()}>{busy ? "正在加入…" : "确认加入"}</Button>}
      </div>
    </ForgeActionDialog>
  )
}

export function PublishForgeSourceButton({
  notebookId, selection, label = "加入来源", onPublished, onOpenSource,
}: {
  notebookId: string
  selection: ForgeSourceSelection
  label?: string
  onPublished?: (notice: string) => void
  onOpenSource?: (sourceId: string) => void
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button type="button" size="sm" variant="outline" onClick={() => setOpen(true)}>
        <BookPlus size={13} /><span>{label}</span>
      </Button>
      {open && <PublishForgeSourceDialog notebookId={notebookId} initialSelection={selection}
        onPublished={onPublished} onOpenSource={onOpenSource} onClose={() => setOpen(false)} />}
    </>
  )
}
