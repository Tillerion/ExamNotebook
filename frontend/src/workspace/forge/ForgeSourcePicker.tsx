import { createContext, useContext } from "react"
import { useCallback, useEffect, useRef, useState } from "react"
import { WorkContext } from "../tabs/tabProtection"
import { ChevronDown, ChevronRight } from "lucide-react"
import { StrokeCheckbox } from "../motion"
import { IconFolder, IconFolderNotes, SourceKindIcon } from "../icons"
import {
  getCachedSourceFolders,
  getCachedSources,
  setCachedSourceFolders,
  subscribeSourceFoldersCache,
  subscribeSourcesCache,
} from "../sources/sourceCache"
import { groupSourceItems } from "../sources/sourceGroups"
import { listSourceFolders } from "../sources/sourcesApi"
import type { SourceItem } from "../sources/types"

function readySources(notebookId: string) {
  return (getCachedSources(notebookId) ?? []).filter((source) => source.index_status === "ready")
}

export const ForgeSeed = createContext<{course:string; ids:string[]}|undefined>(undefined)

export function useForgeSourceSelection(notebookId: string) {
  const seed = useContext(ForgeSeed)
  const [sources, setSources] = useState(() => readySources(notebookId))
  const [selectedSourceIds, setSelection] = useState(() => sources.map((source) => source.id))
  const selectionInitialized = useRef(sources.length > 0)
  const activeNotebook = useRef(notebookId)

  useEffect(() => {
    if (activeNotebook.current !== notebookId) {
      activeNotebook.current = notebookId
      selectionInitialized.current = false
      setSelection([])
    }
    const sync = () => {
      const ready = readySources(notebookId)
      setSources(ready)
      const ids = new Set(ready.map((source) => source.id))
      if (!selectionInitialized.current && ids.size > 0) {
        selectionInitialized.current = true
        setSelection([...ids])
      }
      // Keep the user's selection through a rebuild or deletion until they confirm a change.
    }
    sync()
    return subscribeSourcesCache(notebookId, sync)
  }, [notebookId])

  useEffect(() => {
    if (seed?.course !== notebookId) return
    selectionInitialized.current = true
    setSelection([...new Set(seed.ids)])
  }, [seed, notebookId])

  const work = useContext(WorkContext)
  const setSelectedSourceIds = useCallback((ids: string[]) => {
    if (work) work.draft = Symbol()
    selectionInitialized.current = true
    setSelection(ids)
  }, [work])

  return { sources, selectedSourceIds, setSelectedSourceIds }
}

interface ForgeSourcePickerProps {
  notebookId: string
  compact?: boolean
  label: string
  sources: readonly SourceItem[]
  selectedSourceIds: readonly string[]
  onChange: (ids: string[]) => void
}

export function ForgeSourcePicker({
  notebookId, label, compact, sources, selectedSourceIds, onChange,
}: ForgeSourcePickerProps) {
  const [folders, setFolders] = useState(() => getCachedSourceFolders(notebookId) ?? [])
  const [search, setSearch] = useState("")
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set())

  useEffect(() => {
    const sync = () => setFolders(getCachedSourceFolders(notebookId) ?? [])
    sync()
    const unsubscribe = subscribeSourceFoldersCache(notebookId, sync)
    const controller = new AbortController()
    if (getCachedSourceFolders(notebookId) === undefined) {
      void listSourceFolders(notebookId, controller.signal).then((next) => {
        if (!controller.signal.aborted && getCachedSourceFolders(notebookId) === undefined) {
          setCachedSourceFolders(notebookId, next)
        }
      }).catch(() => { /* Ungrouped files remain selectable. */ })
    }
    return () => {
      controller.abort()
      unsubscribe()
    }
  }, [notebookId])

  const selected = new Set(selectedSourceIds)
  const count = sources.filter((source) => selected.has(source.id)).length
  const groups = groupSourceItems(sources, folders, search)

  function toggleItems(items: readonly SourceItem[], checked: boolean) {
    const next = new Set(selectedSourceIds)
    for (const { id } of items) {
      if (checked) next.add(id)
      else next.delete(id)
    }
    onChange([...next])
  }

  const [expanded, setExpanded] = useState(false)
  if (!sources.length && !selected.size) return compact ? <p className="sn-plan-empty">暂无可检索资料。可从来源栏导入并建立索引，或选择自由生成。</p> : null
  return (
    <section className="sn-forge-sources-box" aria-label={label}>
      {count < selected.size && (
        <p className="sn-forge-field-hint" role="alert">
          所选资料可用 {count}/{selected.size} 份。请等待索引，或
          <button type="button" className="sn-forge-link-btn"
            onClick={() => onChange(sources.filter((source) => selected.has(source.id)).map((source) => source.id))}>
            移除未就绪项
          </button>
        </p>
      )}
      <div className="sn-forge-sources-head">
        <strong>来源资料</strong>
        <div className="sn-forge-sources-ops">
          <span role="status">已选 {count} / {sources.length}</span>
          {compact && <button type="button" className="sn-forge-link-btn" data-edit-sources="" aria-expanded={expanded}
            onClick={() => setExpanded(v => !v)}>{expanded ? "收起来源" : "修改来源"}</button>}
          {(!compact || expanded) && <>
          <button type="button" className="sn-forge-link-btn" disabled={count === sources.length}
            onClick={() => onChange(sources.map((source) => source.id))}>全选</button>
          <button type="button" className="sn-forge-link-btn" disabled={selected.size === 0}
            onClick={() => onChange([])}>清空</button>
          </>}
        </div>
      </div>
      {(!compact || expanded) && <>
      {compact && !count && <small aria-live="polite">请选择来源资料，或开启自由生成。</small>}
      <input type="search" className="sn-forge-input" value={search}
        aria-label="搜索文件名或文件夹名" placeholder="搜索文件名或文件夹名"
        onChange={(event) => setSearch(event.currentTarget.value)} />
      <div className="sn-forge-source-list">
        {groups.length === 0 && <p className="sn-forge-field-hint">没有匹配的文件或文件夹</p>}
        {groups.map((group) => {
          const selectedCount = group.items.filter((item) => selected.has(item.id)).length
          const checked = selectedCount === group.items.length
          const mixed = !checked && selectedCount > 0
          const open = Boolean(search.trim()) || !collapsed.has(group.key)
          const FolderIcon = group.systemKind === "notes" ? IconFolderNotes : IconFolder
          return (
            <div className="sn-forge-source-group" key={group.key}>
              <div className="sn-forge-source-folder">
                <button type="button" aria-expanded={open} disabled={Boolean(search.trim())}
                  onClick={() => setCollapsed((prev) => {
                    const next = new Set(prev)
                    if (open) next.add(group.key)
                    else next.delete(group.key)
                    return next
                  })}>
                  {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                  <FolderIcon size={16} />
                  <span>{group.label}</span>
                </button>
                <span className="sn-forge-source-count">{selectedCount} / {group.items.length}</span>
                <StrokeCheckbox
                  checked={checked}
                  indeterminate={mixed}
                  aria-label={`选择文件夹：${group.label}`}
                  onChange={(event) => toggleItems(group.items, event.currentTarget.checked)}
                />
              </div>
              {open && (
                <ul>
                  {group.visibleItems.map((source) => (
                    <li key={source.id}>
                      <label className="sn-forge-source-file">
                        <SourceKindIcon kind={source.kind} size={15} />
                        <span title={source.filename}>{source.filename}</span>
                        <StrokeCheckbox
                          checked={selected.has(source.id)}
                          aria-label={source.filename}
                          onChange={(event) => toggleItems([source], event.currentTarget.checked)}
                        />
                      </label>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )
        })}
      </div>
      </>}
    </section>
  )
}
