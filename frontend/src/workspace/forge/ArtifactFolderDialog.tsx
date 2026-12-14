import { useEffect, useState } from "react"
import { Button } from "../../components/ui/button"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { getArtifactFolders, listForgeFolders, saveArtifactFolders, type ForgeFeedItem, type ForgeFolder } from "./forgeApi"

export function ArtifactFolderDialog({
  notebookId, entry, onClose, onChanged,
}: {
  notebookId: string
  entry: ForgeFeedItem
  onClose: () => void
  onChanged: () => void
}) {
  const [folders, setFolders] = useState<ForgeFolder[]>()
  const [original, setOriginal] = useState<string[]>([])
  const [selected, setSelected] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  useEffect(() => {
    const controller = new AbortController()
    void Promise.all([
      listForgeFolders(notebookId, "artifacts", controller.signal),
      getArtifactFolders(notebookId, entry, controller.signal),
    ]).then(([data, ids]) => {
      if (controller.signal.aborted) return
      setFolders(data.folders)
      setOriginal(ids)
      setSelected(ids)
    }).catch((err: unknown) => {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "读取文件夹失败")
    })
    return () => controller.abort()
  }, [notebookId, entry])

  const add = selected.filter((id) => !original.includes(id))
  const remove = original.filter((id) => !selected.includes(id))
  return (
    <ForgeActionDialog title="管理成果文件夹" onClose={() => { if (!busy) onClose() }}>
      <p>{entry.title}</p>
      {!folders && !error && <p role="status">正在读取文件夹…</p>}
      {folders?.length === 0 && <p>在「已生成内容 → 我的文件夹」新建文件夹后可加入成果。</p>}
      {!!folders?.length && <fieldset className="sn-forge-action-cards" disabled={busy}>
        <legend>可加入多个文件夹</legend>
        {folders.map((folder) => (
          <label key={folder.id}>
            <input type="checkbox" checked={selected.includes(folder.id)} onChange={(event) => {
              setSelected((previous) => event.target.checked ? [...previous, folder.id] : previous.filter((id) => id !== folder.id))
            }} />
            {folder.name}
          </label>
        ))}
      </fieldset>}
      {error && <p role="alert">{error}</p>}
      <div className="sn-forge-action-buttons">
        <Button type="button" variant="outline" onClick={onClose} disabled={busy}>取消</Button>
        <Button type="button" disabled={busy || (!add.length && !remove.length)} onClick={async () => {
          setBusy(true)
          setError("")
          try {
            await saveArtifactFolders(notebookId, entry, add, remove)
            onChanged()
            onClose()
          } catch (err) {
            setError(err instanceof Error ? err.message : "保存文件夹归类失败")
            setBusy(false)
          }
        }}>{busy ? "正在保存…" : "保存"}</Button>
      </div>
    </ForgeActionDialog>
  )
}
