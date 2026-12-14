import type { ReactNode } from "react"
import { FolderOpen } from "lucide-react"

export function ForgeFolderCard({
  name, count, unit, icon, iconClass, onOpen,
}: {
  name: string
  count: number
  unit: "题" | "项"
  icon?: ReactNode
  iconClass?: string
  onOpen: () => void
}) {
  return (
    <button type="button" className="sn-collection-folder" onClick={onOpen}>
      <span className={`sn-collection-folder-icon ${iconClass ?? ""}`} aria-hidden="true">{icon ?? <FolderOpen size={20} />}</span>
      <span>{name}</span>
      <small>{count} {unit}</small>
    </button>
  )
}
