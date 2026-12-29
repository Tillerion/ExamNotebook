import { remote } from "../../cloud/client"
import { download, WorkspaceLink } from "../../cloud/Media"
import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react"
import "../workspaceContextMenu.css"
import { Button } from "../../components/ui/button"
import { listSources } from "../sources/sourcesApi"
import type { SourceItem } from "../sources/types"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { ArtifactFolderDialog } from "./ArtifactFolderDialog"
import { forgeSourceStatus, PublishForgeSourceDialog } from "./PublishForgeSourceButton"
import {
  audioOverviewDownloadUrl, deleteAudioOverview, deleteExamPaper, deleteInteractiveHtmlArtifact,
  deleteMindMap, deletePresentation, deleteQuizSession, deleteReport, deleteStudyBook, downloadForgeFileBlob,
  getExamPaperPdfUrl, getInteractiveHtmlExportUrl, presentationExportUrl, renameForgeArtifact, reportExportUrl,
  studyBookExportUrl, type ForgeFeedItem, type ForgeSourceSelection,
} from "./forgeApi"

export type ForgeMenuTarget = { entry: ForgeFeedItem; left: number; top: number; trigger: HTMLElement }
type Action = "publish" | "sources" | "properties" | "delete" | "rename" | "folders"

const removers = {
  exam_paper: deleteExamPaper,
  report: deleteReport,
  mindmap: deleteMindMap,
  quiz: deleteQuizSession,
  interactive_html: deleteInteractiveHtmlArtifact,
  audio_overview: deleteAudioOverview,
  study_book: deleteStudyBook,
}

function sourceSelection(entry: ForgeFeedItem): ForgeSourceSelection | null {
  if (entry.kind === "flashcards") return { kind: "flashcards", card_ids: [] }
  if (entry.kind === "quiz" || entry.kind === "presentation" || entry.kind === "audio_overview" || !entry.revision) return null
  return { kind: entry.kind, revision: entry.revision, asset_id: entry.id }
}

function PublishedSources({
  notebookId, entry, onOpenSource,
}: { notebookId: string; entry: ForgeFeedItem; onOpenSource: (id: string) => void }) {
  const [sources, setSources] = useState<SourceItem[] | null>(null)
  const [error, setError] = useState("")
  useEffect(() => {
    const controller = new AbortController()
    void listSources(notebookId, controller.signal).then((items) => {
      const matching = items.filter((item) => {
        const origin = item.forge_provenance
        return origin?.kind === entry.kind && (entry.kind === "flashcards" || origin.asset_id === entry.id)
      })
      setSources(matching.sort((a, b) => b.created_at.localeCompare(a.created_at)))
    }).catch(() => { if (!controller.signal.aborted) setError("无法读取来源，请重试。") })
    return () => controller.abort()
  }, [notebookId, entry.kind, entry.id])

  if (error) return <p role="alert">{error}</p>
  if (!sources) return <p role="status">正在读取来源…</p>
  if (sources.length === 0) return <p>此成果暂无已发布来源。</p>
  return (
    <ul className="sn-forge-action-sources">
      {sources.map((source) => (
        <li key={source.id}>
          <button type="button" className="sn-sources-context-item" onClick={() => onOpenSource(source.id)}>{source.filename}</button>
          <small>{forgeSourceStatus(source)}{source.forge_provenance?.revision === entry.revision && entry.revision ? " · 当前版本" : ""}</small>
        </li>
      ))}
    </ul>
  )
}

export function ForgeFeedActions({
  notebookId, target, onDismiss, onOpen, onOpenSource, onChanged, onExportNotice,
}: {
  notebookId: string
  target: ForgeMenuTarget
  onExportNotice?: (message: string | null) => void
  onDismiss: () => void
  onOpen: (item: ForgeFeedItem) => void
  onOpenSource: (sourceId: string) => void
  onChanged: () => void
}) {
  const { entry, trigger } = target
  const menu = useRef<HTMLDivElement>(null)
  const [action, setAction] = useState<Action | null>(null)
  const [title, setTitle] = useState(entry.title)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  function fileAction(format: "md" | "pdf", href: string, label: string) {
    const props = { className: "sn-sources-context-item", role: "menuitem" }
    if (!remote) return <WorkspaceLink key={format} {...props} download href={href} onClick={dismiss}>{label}</WorkspaceLink>
    // A remote WorkspaceLink has a placeholder href until the authenticated fetch finishes.
    return <button key={format} {...props} type="button" data-exam-export={format}
      onClick={() => { dismiss(); void download(href) }}>{label}</button>
  }

  const selection = sourceSelection(entry)
  // The menu owns the entry selected by the user, even if the feed refreshes underneath it.
  const remove = entry.kind === "flashcards" ? undefined
    : entry.kind === "presentation" ? () => deletePresentation(notebookId, entry)
    : removers[entry.kind]

  useLayoutEffect(() => {
    if (action || !menu.current) return
    const element = menu.current
    const { width, height } = element.getBoundingClientRect()
    element.style.left = `${Math.max(6, Math.min(target.left, innerWidth - width - 6))}px`
    element.style.top = `${Math.max(6, Math.min(target.top, innerHeight - height - 6))}px`
    element.querySelector<HTMLElement>('[role="menuitem"]')?.focus({ preventScroll: true })
  }, [action, target])

  function dismiss() {
    trigger.focus({ preventScroll: true })
    onDismiss()
  }

  async function downloadSlides(format: "pptx" | "pdf") {
    dismiss()
    onExportNotice?.(null)
    try {
      const warning = await downloadForgeFileBlob(
        presentationExportUrl(notebookId, entry.id, format),
        `${entry.title || "presentation"}.${format}`,
      )
      if (warning) onExportNotice?.(`${entry.title} · ${warning}`)
    } catch (err) {
      onExportNotice?.(err instanceof Error ? err.message : "导出失败")
    }
  }

  useEffect(() => {
    if (action) return
    function onPointerDown(event: PointerEvent) {
      if (!menu.current?.contains(event.target as Node)) onDismiss()
    }
    document.addEventListener("pointerdown", onPointerDown, true)
    window.addEventListener("resize", onDismiss)
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true)
      window.removeEventListener("resize", onDismiss)
    }
  }, [action, onDismiss])

  function handleKeys(event: KeyboardEvent) {
    if (event.key === "Escape") {
      event.preventDefault()
      event.stopPropagation()
      dismiss()
      return
    }
    if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return
    const items = Array.from(menu.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])
    if (!items.length) return
    event.preventDefault()
    const index = items.indexOf(document.activeElement as HTMLElement)
    const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
      : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length
    items[next]?.focus()
  }

  async function deleteResult() {
    if (!remove) return
    setBusy(true)
    try {
      await remove(notebookId, entry.id)
      onChanged()
      onDismiss()
    } catch (err) {
      if ((err as { status?: number } | null)?.status === 409) {
        onChanged()
      }
      setError(err instanceof Error ? err.message : "删除失败")
      setBusy(false)
    }
  }

  async function renameResult() {
    const nextTitle = title.trim()
    if (busy || !nextTitle || nextTitle === entry.title) return
    setBusy(true)
    setError("")
    try {
      await renameForgeArtifact(notebookId, entry, nextTitle)
      onChanged()
      dismiss()
    } catch (err) {
      setError(err instanceof Error ? err.message : "重命名失败")
      setBusy(false)
    }
  }

  function openSource(id: string) {
    onDismiss()
    onOpenSource(id)
  }

  if (action === "publish" && selection) {
    return <PublishForgeSourceDialog notebookId={notebookId} initialSelection={selection} title={entry.title}
      onClose={dismiss} onOpenSource={openSource} />
  }
  if (action === "folders") {
    return <ArtifactFolderDialog notebookId={notebookId} entry={entry} onClose={dismiss} onChanged={onChanged} />
  }
  if (action === "rename") {
    return (
      <ForgeActionDialog title="重命名成果" onClose={() => { if (!busy) dismiss() }}>
        <form onSubmit={(event) => { event.preventDefault(); void renameResult() }}>
          <label className="sn-forge-action-choice">
            <span>成果名称</span>
            <input className="sn-forge-input" maxLength={120} autoFocus value={title}
              onChange={(event) => setTitle(event.target.value)} disabled={busy} />
          </label>
          {error && <p role="alert">{error}</p>}
          <div className="sn-forge-action-buttons">
            <Button type="button" variant="outline" onClick={dismiss} disabled={busy}>取消</Button>
            <Button type="submit" disabled={busy || !title.trim() || title.trim() === entry.title}>{busy ? "正在保存…" : "保存"}</Button>
          </div>
        </form>
      </ForgeActionDialog>
    )
  }
  if (action) {
    return (
      <ForgeActionDialog title={action === "sources" ? "已发布来源" : action === "delete" ? "删除成果" : "成果属性"} onClose={dismiss}>
        <p>{entry.title}{action === "delete" && entry.kind === "presentation" && entry.revision ? ` · v${entry.revision}` : ""}</p>
        {action === "delete" ? (
          <>
            <p>确定删除这份 Forge 成果？已发布的来源可在来源栏中管理。</p>
            {error && <p role="alert">{error}</p>}
            <div className="sn-forge-action-buttons">
              <Button type="button" variant="outline" onClick={dismiss}>取消</Button>
              <Button type="button" variant="destructive" disabled={busy} onClick={() => void deleteResult()}>确认删除</Button>
            </div>
          </>
        ) : (
          <>
            {action === "properties" && (
              <dl className="sn-forge-action-details">
                <dt>类型</dt><dd>{entry.badge}</dd>
                {entry.revision && <><dt>当前版本</dt><dd>v{entry.revision}</dd></>}
                {entry.created_at && <><dt>生成时间</dt><dd>{new Date(entry.created_at).toLocaleString("zh-CN")}</dd></>}
                <dt>更新时间</dt><dd>{new Date(entry.updated_at).toLocaleString("zh-CN")}</dd>
              </dl>
            )}
            {selection && <PublishedSources notebookId={notebookId} entry={entry} onOpenSource={openSource} />}
            <div className="sn-forge-action-buttons"><Button type="button" variant="outline" onClick={dismiss}>关闭</Button></div>
          </>
        )}
      </ForgeActionDialog>
    )
  }

  return (
    <div ref={menu} className="sn-sources-context-menu sn-forge-feed-menu" role="menu" aria-label="成果操作"
      onKeyDown={handleKeys} onContextMenu={(event) => event.preventDefault()}>
      <button type="button" className="sn-sources-context-item" role="menuitem" onClick={() => { onDismiss(); onOpen(entry) }}>打开</button>
      <button type="button" className="sn-sources-context-item" role="menuitem" onClick={() => setAction("rename")}>重命名</button>
      <button type="button" className="sn-sources-context-item" role="menuitem" onClick={() => setAction("folders")}>管理文件夹</button>
      {selection && (
        <>
          <button type="button" className="sn-sources-context-item" role="menuitem" onClick={() => setAction("publish")}>加入来源</button>
          <button type="button" className="sn-sources-context-item" role="menuitem" onClick={() => setAction("sources")}>查看已发布来源</button>
        </>
      )}
      {entry.kind === "report" && entry.revision && (["md", "pdf"] as const).map(format =>
        fileAction(format, reportExportUrl(notebookId, entry.id, entry.revision!, format),
          format === "md" ? "下载 Markdown" : "下载 PDF"))}
      {entry.kind === "exam_paper" && fileAction("pdf",
        getExamPaperPdfUrl(notebookId, entry.id, { mode: "student" }), "下载学生卷 PDF")}
      {entry.kind === "interactive_html" && (
        <WorkspaceLink className="sn-sources-context-item" role="menuitem" download
          href={getInteractiveHtmlExportUrl(notebookId, entry.id, entry.revision)} onClick={dismiss}>导出离线 HTML</WorkspaceLink>
      )}
      {entry.kind === "presentation" && (
        <>
          <button
            type="button"
            className="sn-sources-context-item"
            data-exam-export="md"
            role="menuitem"
            onClick={() => {
              dismiss()
              void downloadForgeFileBlob(
                presentationExportUrl(notebookId, entry.id, "md"),
                `${entry.title || "presentation"}_PPT大纲.md`,
              )
            }}
          >
            导出 Markdown 大纲 (.md)
          </button>
          {entry.badge !== "PPT 大纲" && (
            <>
              <button
                type="button"
                className="sn-sources-context-item"
                role="menuitem"
                onClick={() => void downloadSlides("pptx")}
              >
                导出可编辑 .pptx
              </button>
              <button
                type="button"
                className="sn-sources-context-item"
                data-exam-export="pdf"
                role="menuitem"
                onClick={() => void downloadSlides("pdf")}
              >
                导出高清 PDF
              </button>
            </>
          )}
        </>
      )}
      {entry.kind === "audio_overview" && (
        <WorkspaceLink className="sn-sources-context-item" role="menuitem" download
          href={audioOverviewDownloadUrl(notebookId, entry.id)} onClick={dismiss}>下载 MP3 音频</WorkspaceLink>
      )}
      {entry.kind === "study_book" && (
        <>
          <button
            type="button"
            className="sn-sources-context-item"
            data-exam-export="md"
            role="menuitem"
            onClick={() => {
              dismiss()
              void downloadForgeFileBlob(
                studyBookExportUrl(notebookId, entry.id, "md"),
                `${entry.title || "study-book"}.md`,
              )
            }}
          >
            导出全书 Markdown (.md)
          </button>
          <button
            type="button"
            className="sn-sources-context-item"
            data-exam-export="pdf"
            role="menuitem"
            onClick={() => {
              dismiss()
              void downloadForgeFileBlob(
                studyBookExportUrl(notebookId, entry.id, "pdf"),
                `${entry.title || "study-book"}.pdf`,
              )
            }}
          >
            导出全书 PDF (.pdf)
          </button>
        </>
      )}
      <button type="button" className="sn-sources-context-item" role="menuitem" onClick={() => setAction("properties")}>属性</button>
      {remove && (
        <>
          <div className="sn-sources-context-sep" role="separator" />
          <button type="button" className="sn-sources-context-item is-danger" role="menuitem" onClick={() => setAction("delete")}>删除</button>
        </>
      )}
    </div>
  )
}
