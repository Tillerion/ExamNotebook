import { HeaderFold } from "../HeaderFold"
import { useDeferredValue, useEffect, useState } from "react"
import { FolderOpen } from "lucide-react"
import { Button } from "../../components/ui/button"
import { ForgeFeedList, forgeColorTone } from "./ForgeFeedList"
import { StudioKindIcon } from "../icons"
import { ForgeFolderCard } from "./ForgeFolderCard"
import { ForgeFolderDialog, type FolderAction } from "./ForgeFolderDialog"
import { browseForgeLibrary, type ForgeFeedItem, type ForgeLibraryMode, type ForgeLibraryPage } from "./forgeApi"
import { ForgeNoticeBanner, ForgeNoticeStack } from "./ForgeNoticeBanner"

const OPTIONS: [ForgeLibraryMode, string][] = [
  ["all", "全部"], ["types", "按类型"], ["folders", "我的文件夹"],
]
const PAGE_SIZE = 24

export function ForgeLibraryView({
  notebookId, notebookTitle, initialMode = "all", refreshNonce, onOpen, onOpenSource, onChanged, embedded = false,
}: {
  notebookId: string
  notebookTitle: string
  initialMode?: ForgeLibraryMode
  refreshNonce?: number
  onOpen?: (entry: ForgeFeedItem) => void
  onOpenSource?: (id: string) => void
  onChanged?: () => void
  embedded?: boolean
}) {
  const [mode, setMode] = useState<ForgeLibraryMode>(initialMode)
  const [groupId, setGroupId] = useState<string>()
  const [folderId, setFolderId] = useState<string>()
  const [search, setSearch] = useState("")
  const deferredSearch = useDeferredValue(search)
  const [offset, setOffset] = useState(0)
  const [page, setPage] = useState<ForgeLibraryPage>()
  const [reload, setReload] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [folderAction, setFolderAction] = useState<FolderAction>()

  useEffect(() => {
    setGroupId(undefined)
    setFolderId(undefined)
    setSearch("")
    setOffset(0)
    setFolderAction(undefined)
  }, [notebookId])
  const activeGroup = page?.groups.find((group) => group.id === groupId)
  const activeFolder = page?.folders.find((folder) => folder.id === folderId)
  const listMode = mode === "all" || Boolean(groupId || folderId)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError("")
    void browseForgeLibrary(notebookId, {
      category: groupId, folder_id: folderId, search: deferredSearch, offset, limit: PAGE_SIZE,
    }, controller.signal).then((result) => {
      if (controller.signal.aborted) return
      if (offset > 0 && offset >= result.total) {
        setOffset(Math.floor(Math.max(0, result.total - 1) / PAGE_SIZE) * PAGE_SIZE)
        return
      }
      setPage(result)
    }).catch((err: unknown) => {
      if (!controller.signal.aborted) {
        setPage(undefined)
        setError(err instanceof Error ? err.message : "无法读取 Forge 成果")
      }
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [notebookId, groupId, folderId, deferredSearch, offset, refreshNonce, reload])

  function goBack() {
    setGroupId(undefined)
    setFolderId(undefined)
    setOffset(0)
    setSearch("")
  }

  function update() {
    setReload((value) => value + 1)
    onChanged?.()
  }

  return (
    <div className={`sn-forge-view sn-forge-library${embedded ? " is-embedded" : ""}`} data-testid="forge-library-view">
      {!embedded && <header className="sn-forge-header">
        <div className="sn-forge-header-left">
          <span className="sn-forge-header-icon"><FolderOpen size={17} /></span>
          <h2 className="sn-forge-header-title" title={notebookTitle}>已生成内容</h2>
        </div>
      </header>}
      <div className="sn-collection-nav sn-collection-controls">
        <HeaderFold surface="library" />
        {!embedded && <div className="sn-forge-seg sn-forge-library-shortcuts" role="group" aria-label="成果浏览方式">
          {OPTIONS.map(([value, label]) => (
            <button type="button" key={value} aria-pressed={value === mode} className={value === mode ? "is-active" : ""}
              onClick={() => { setMode(value); goBack() }}>{label}</button>
          ))}
        </div>}
        {mode === "folders" && !folderId && (
          <Button size="sm" variant="outline" onClick={() => setFolderAction({ type: "create" })}>新建文件夹</Button>
        )}
      </div>
      {(groupId || folderId) && <nav className="sn-collection-nav sn-collection-controls" aria-label="成果文件夹位置">
        <Button size="sm" variant="ghost" onClick={goBack}>{groupId ? "返回类型" : "返回我的文件夹"}</Button>
        <strong>{activeGroup ? `${notebookTitle} · ${activeGroup.name}` : activeFolder?.name}</strong>
        {activeFolder && <>
          <Button size="sm" variant="ghost" aria-label="重命名文件夹"
            onClick={() => setFolderAction({ type: "rename", folder: activeFolder })}>重命名</Button>
          <Button size="sm" variant="ghost" aria-label="删除文件夹"
            onClick={() => setFolderAction({ type: "delete", folder: activeFolder })}>删除</Button>
        </>}
      </nav>}
      {listMode && <div className="sn-collection-nav sn-collection-controls">
        <input className="sn-forge-input sn-collection-search" type="search" aria-label="搜索已生成内容"
          placeholder="搜索成果名称" maxLength={240} value={search} onChange={(event) => { setSearch(event.target.value); setOffset(0) }} />
        {!loading && page && <span className="sn-collection-count" role="status">共 {page.total} 项</span>}
      </div>}
      <ForgeNoticeStack>
        {error && (
          <ForgeNoticeBanner
            tone="error"
            message={error}
            action={
              <Button size="sm" variant="ghost" onClick={groupId || folderId ? goBack : update}>
                {groupId || folderId ? "返回列表" : "重试"}
              </Button>
            }
            onDismiss={() => setError("")}
          />
        )}
      </ForgeNoticeStack>
      <div className="sn-forge-body">
        {loading && !page ? <p role="status">正在读取成果…</p> : listMode ? (
          <>
            {page?.items.length ? <ForgeFeedList notebookId={notebookId} entries={page.items} testId="forge-library-items"
              onOpen={onOpen} onOpenSource={onOpenSource} onChanged={update} />
              : !loading && !error && <p className="sn-forge-empty">{search.trim()
                ? "没有符合搜索条件的成果。" : "这里还没有生成成果。"}</p>}
            {!!page && page.total > PAGE_SIZE && (
              <nav className="sn-collection-controls" aria-label="成果分页">
                <Button variant="outline" size="sm" disabled={loading || offset === 0} onClick={() => setOffset(offset - PAGE_SIZE)}>上一页</Button>
                <span className="sn-collection-count">{1 + Math.floor(offset / PAGE_SIZE)} / {Math.ceil(page.total / PAGE_SIZE)}</span>
                <Button variant="outline" size="sm" disabled={loading || offset + PAGE_SIZE >= page.total} onClick={() => setOffset(offset + PAGE_SIZE)}>下一页</Button>
              </nav>
            )}
          </>
        ) : mode === "types" ? (
          page?.groups.length ? <div className="sn-collection-folders">
            {page.groups.map((group) => <ForgeFolderCard key={group.id}
              name={`${notebookTitle} · ${group.name}`} count={group.count} unit="项"
              icon={<StudioKindIcon kind={group.kind === "exam_paper" ? "exam-paper" : group.kind === "interactive_html" ? "interactive-html" : group.kind === "presentation" ? "slides" : group.kind === "audio_overview" ? "audio" : group.kind === "study_book" ? "study-book" : group.kind} size={18} />}
              iconClass={`sn-forge-tone-${forgeColorTone(group.kind)}`} onOpen={() => setGroupId(group.id)} />)}
          </div> : !loading && !error && <p className="sn-forge-empty">生成成果后，这里会按类型归类。</p>
        ) : (
          page?.folders.length ? <div className="sn-collection-folders">
            {page.folders.map((folder) => <ForgeFolderCard key={folder.id} name={folder.name}
              count={folder.count} unit="项" onOpen={() => setFolderId(folder.id)} />)}
          </div> : !loading && !error && <p className="sn-forge-empty">可以新建文件夹，把不同类型成果放在一起。</p>
        )}
      </div>
      {folderAction && <ForgeFolderDialog notebookId={notebookId} scope="artifacts" action={folderAction}
        onClose={() => setFolderAction(undefined)} onChanged={() => {
          if (folderAction.type === "delete") goBack()
          setFolderAction(undefined)
          update()
        }} />}
    </div>
  )
}
