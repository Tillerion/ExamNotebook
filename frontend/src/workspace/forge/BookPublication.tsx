import { saveBlob } from "../../cloud/Media"
import { apiFetch as fetch } from "../../cloud/client"
import { lazy, Suspense, useEffect, useRef, useState } from "react"
import { CheckCircle2, Download, X } from "lucide-react"
import { useReadingPalette } from "../readingPalette"
import { studyBookExportUrl, type BookDetailItem, type BookChapterItem } from "./forgeApi"

const PdfCanvasViewer = lazy(() => import("../sources/PdfCanvasViewer"))
const modes = [
  ["standard", "标准出版", "白纸墨色正文，保留图表配色"],
  ["theme", "跟随主题", "采用当前主题色与阅读背景"],
  ["mono", "简约黑白", "以线型和标注区分数据系列"],
] as const
type Mode = typeof modes[number][0]

export function hasHandout(chapter: BookChapterItem) {
  return chapter.status === "ready" && chapter.blocks.some(b =>
    b.block_type !== "looseleaf_ref" && Object.values(b.content).some(value =>
      Array.isArray(value) ? value.length > 0 : typeof value === "string" && value.trim().length > 0))
}

export function BookPublication({ book, chapter, onClose }: {
  book: BookDetailItem
  chapter?: BookChapterItem | null
  onClose: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [mode, setMode] = useState<Mode>("standard")
  const [single, setSingle] = useState(false)
  const [job, setJob] = useState<"preview" | "save" | null>(null)
  const [pdf, setPdf] = useState<{ url: string; blob: Blob; fallback: boolean; key: string }>()
  const [error, setError] = useState("")
  const { accent, paper } = useReadingPalette()
  const chapterId = single ? chapter?.id : undefined
  const query = new URLSearchParams({ style: mode, preview: "true" })
  if (mode === "theme") { query.set("accent", accent); query.set("paper", paper) }
  const endpoint = studyBookExportUrl(book.notebook_id, book.id, "pdf", chapterId) + "&" + query
  const filename = (book.title + (chapterId ? "_第" + chapter?.chapter_index + "章" : "") + ".pdf").replace(/[\\/:*?"<>|]/g, "_")
  const current = pdf?.key === endpoint ? pdf : null
  const [view, setView] = useState(false)

  useEffect(() => {
    const node = dialog.current!
    node.showModal()
    return () => node.close()
  }, [])
  useEffect(() => () => { if (pdf) URL.revokeObjectURL(pdf.url) }, [pdf])
  useEffect(() => {
    if (!job) return
    const controller = new AbortController()
    const task = async () => {
      try {
        let file = current
        if (!file) {
          const response = await fetch(endpoint, { signal: controller.signal, credentials: "same-origin" })
          if (!response.ok) {
            const body = await response.json().catch(() => null)
            throw new Error(body?.detail?.message || "讲义排版失败，请重试。")
          }
          const data = await response.arrayBuffer()
          if (controller.signal.aborted) return
          if (new TextDecoder().decode(data.slice(0, 5)) !== "%PDF-") throw new Error("未收到有效的 PDF。")
          const blob = new Blob([data], { type: "application/pdf" })
          file = {
            blob, url: URL.createObjectURL(blob),
            fallback: response.headers.get("X-Forge-Pdf-Fallback") === "text",
            key: endpoint,
          }
          setPdf(file)
        }
        if (job === "preview") setView(true)
        else saveBlob(file.blob, filename)
      } catch (e) {
        if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "排版失败，请重试。")
      } finally {
        if (!controller.signal.aborted) setJob(null)
      }
    }
    void task()
    return () => controller.abort()
  }, [job, endpoint, filename, current])

  return <dialog ref={dialog} className="sn-publication" aria-label="导出讲义"
    onCancel={onClose} onClick={e => { if (e.target === e.currentTarget) onClose() }}
    onKeyDown={e => e.stopPropagation()}>
    <section data-preview={view && !!current}>
      <header><strong>{view ? "讲义预览" : "导出讲义"}</strong>
        <button type="button" className="sn-icon-btn" aria-label="关闭讲义" onClick={onClose}><X size={18}/></button>
      </header>
      <div className="sn-publication-name">{book.title} · {chapterId ? "第 " + chapter?.chapter_index + " 章" : "全书"}</div>
      {view && current ? <div className="sn-publication-viewer">
        <Suspense fallback="正在打开讲义…"><PdfCanvasViewer filename={filename} url={current.url} previewBlob={current.blob}
          downloadUrl={current.url} initiallyFitWidth /></Suspense>
      </div> : <>
        {chapter && hasHandout(chapter) && <label><input type="checkbox" disabled={!!job} checked={single}
          onChange={e => { setSingle(e.target.checked); setError("") }}/> 仅导出当前章</label>}
        {modes.map(([key, title, detail]) => <button key={key} className="sn-publication-mode"
          type="button" aria-pressed={mode === key} disabled={!!job} onClick={() => { setMode(key); setError("") }}>
          <b style={{ background: key === "theme" ? paper : "#fff", color: key === "theme" ? accent : key === "mono" ? "#111" : "#145c52" }}>Aa</b>
          <span><strong>{title}</strong><small>{detail}</small></span>
          {mode === key && <CheckCircle2 size={17}/>}
        </button>)}
      </>}
      {error && <div role="alert">{error}</div>}
      {current?.fallback && <span role="status">部分公式或图表已回退为文字，请核对预览。</span>}
      <footer>
        <button type="button" disabled={!!job} onClick={() => {
          setError("")
          if (view) setView(false)
          else setJob("preview")
        }}>{view ? "导出设置" : "预览排版"}</button>
        <button type="button" data-exam-export="pdf" disabled={!!job} onClick={() => { setError(""); setJob("save") }}>
          <Download size={16}/>{job ? "正在排版…" : "下载 PDF"}</button>
      </footer>
    </section>
  </dialog>
}
