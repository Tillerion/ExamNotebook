import type { SourceFolder, SourceItem } from "./types"

export function groupSourceItems(
  sources: readonly SourceItem[],
  folders: readonly SourceFolder[],
  search = "",
) {
  const grouped = new Map(folders.map((folder) => [folder.id, [] as SourceItem[]]))
  const unfiled: SourceItem[] = []
  for (const source of sources) {
    const items = (source.folder_id ? grouped.get(source.folder_id) : undefined) ?? unfiled
    items.push(source)
  }

  const groups = folders.map((folder) => ({
    key: folder.id,
    label: folder.name,
    systemKind: folder.system_kind,
    items: grouped.get(folder.id) ?? [],
  }))
  groups.push({ key: "__root__", label: "未分类资料", systemKind: null, items: unfiled })

  const query = search.trim().toLowerCase()
  return groups.flatMap((group) => {
    const visibleItems = group.label.toLowerCase().includes(query)
      ? group.items
      : group.items.filter((source) => source.filename.toLowerCase().includes(query))
    return visibleItems.length ? [{ ...group, visibleItems }] : []
  })
}
