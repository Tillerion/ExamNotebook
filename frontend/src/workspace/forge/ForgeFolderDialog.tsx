import { useState } from "react"
import { Button } from "../../components/ui/button"
import { ForgeActionDialog } from "./ForgeActionDialog"
import { deleteForgeFolder, saveForgeFolder, type ForgeFolder, type ForgeFolderScope } from "./forgeApi"

export type FolderAction = { type: "create" } | { type: "rename" | "delete"; folder: ForgeFolder }

export function ForgeFolderDialog({
  notebookId, scope, action, onClose, onChanged,
}: {
  notebookId: string
  scope: ForgeFolderScope
  action: FolderAction
  onClose: () => void
  onChanged: (folder?: ForgeFolder) => void
}) {
  const [name, setName] = useState(action.type === "create" ? "" : action.folder.name)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState("")
  const removing = action.type === "delete"
  const title = removing ? "删除文件夹" : action.type === "create" ? "新建文件夹" : "重命名文件夹"

  async function submit() {
    if (busy || (!removing && !name.trim())) return
    setBusy(true)
    setError("")
    try {
      if (removing) {
        await deleteForgeFolder(notebookId, scope, action.folder.id)
        onChanged()
      } else {
        onChanged(await saveForgeFolder(notebookId, scope, name.trim(), action.type === "rename" ? action.folder.id : undefined))
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "文件夹操作失败")
      setBusy(false)
    }
  }

  return (
    <ForgeActionDialog title={title} onClose={() => { if (!busy) onClose() }}>
      <form onSubmit={(event) => { event.preventDefault(); void submit() }}>
        {removing ? (
          <p>移除「{action.folder.name}」后，{scope === "mistakes"
            ? `${action.folder.count} 道题回到「未分类」。`
            : `${action.folder.count} 项成果仍可在「全部」中找到。`}</p>
        ) : (
          <label className="sn-forge-action-choice">
            <span>文件夹名称</span>
            <input autoFocus className="sn-forge-input" maxLength={80} value={name} disabled={busy}
              onChange={(event) => setName(event.target.value)} />
          </label>
        )}
        {error && <p role="alert">{error}</p>}
        <div className="sn-forge-action-buttons">
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>取消</Button>
          <Button type="submit" variant={removing ? "destructive" : "default"} disabled={busy || !name.trim()}>
            {busy ? "处理中…" : removing ? "确认删除" : action.type === "create" ? "创建" : "保存"}
          </Button>
        </div>
      </form>
    </ForgeActionDialog>
  )
}
