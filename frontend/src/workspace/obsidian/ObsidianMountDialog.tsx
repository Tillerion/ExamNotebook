import { Choice } from "./../Choice"
import { useEffect, useState } from "react"
import { BookMarked, ExternalLink, Loader2, RefreshCw, Settings, X } from "lucide-react"
import { Button } from "../../components/ui/button"
import {
  getCourseObsidianBinding,
  getObsidianVaultStructure,
  listObsidianVaults,
  scanCourseObsidianMount,
  upsertCourseObsidianBinding,
  type ObsidianCourseBinding,
  type ObsidianMountMode,
  type ObsidianVaultItem,
  type ObsidianVaultStructure,
} from "./obsidianApi"
import { notifyCourseMountChange } from "../sources/sourceCache"
import "./obsidian.css"

export interface ObsidianMountDialogProps {
  notebookId: string
  notebookTitle: string
  onClose: () => void
  onOpenObsidianSettings?: () => void
}

export function ObsidianMountDialog({
  notebookId,
  notebookTitle,
  onClose,
  onOpenObsidianSettings,
}: ObsidianMountDialogProps) {
  const [vaults, setVaults] = useState<ObsidianVaultItem[]>([])
  const [binding, setBinding] = useState<ObsidianCourseBinding | null>(null)
  const [defaultModules, setDefaultModules] = useState<Record<string, boolean>>({})
  const [selectedVaultId, setSelectedVaultId] = useState("")
  const [mountEnabled, setMountEnabled] = useState(true)
  const [mountMode, setMountMode] = useState<ObsidianMountMode>("folder")
  const [mountValue, setMountValue] = useState("")
  const [structure, setStructure] = useState<ObsidianVaultStructure | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadingStruct, setLoadingStruct] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    setLoading(true)
    Promise.all([listObsidianVaults(), getCourseObsidianBinding(notebookId)])
      .then(([vRes, bRes]) => {
        if (!active) return
        setVaults(vRes.vaults)
        setDefaultModules(bRes.default_sync_modules)
        if (bRes.binding) {
          setBinding(bRes.binding)
          setSelectedVaultId(bRes.binding.vault_id)
          setMountEnabled(bRes.binding.mount_enabled)
          setMountMode(bRes.binding.mount_mode)
          setMountValue(bRes.binding.mount_value)
        } else if (vRes.vaults.length > 0) {
          const firstEnabled = vRes.vaults.find((v) => v.enabled) ?? vRes.vaults[0]
          setSelectedVaultId(firstEnabled.id)
          setMountEnabled(true)
        }
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "加载 Obsidian 绑定状态失败")
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [notebookId])

  useEffect(() => {
    if (!selectedVaultId) {
      setStructure(null)
      return
    }
    let active = true
    setLoadingStruct(true)
    getObsidianVaultStructure(selectedVaultId)
      .then((res) => {
        if (active) setStructure(res)
      })
      .catch(() => {
        if (active) setStructure(null)
      })
      .finally(() => {
        if (active) setLoadingStruct(false)
      })
    return () => {
      active = false
    }
  }, [selectedVaultId])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [onClose])

  const changingVault = binding != null && binding.vault_id !== selectedVaultId
  const filterChanged = binding && (
    binding.mount_mode !== mountMode || binding.mount_value !== mountValue || binding.mount_enabled !== mountEnabled
  )
  const handleSaveAndScan = async () => {
    if (!selectedVaultId || saving) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const sameVault = changingVault ? null : binding
      const res = await upsertCourseObsidianBinding(notebookId, {
        base_updated_at: binding?.updated_at ?? null,
        vault_id: selectedVaultId,
        mount_mode: mountMode,
        mount_value: mountValue.trim(),
        mount_enabled: mountEnabled,
        sync_target_subdir: sameVault?.sync_target_subdir ?? "",
        auto_sync: sameVault?.auto_sync ?? false,
        copy_originals: sameVault?.copy_originals ?? false,
        mistake_granularity: sameVault?.mistake_granularity ?? "per_item",
        sync_modules: sameVault?.sync_modules ?? defaultModules,
        scan_now: true,
      })
      setBinding(res.binding)
      if (res.scan) {
        const s = res.scan
        setNotice(
          s.mount_enabled
            ? `${s.scan_complete === false ? "扫描未完整，已保留本库既有挂载" : "挂载完成"}。命中 ${s.matched_count} 篇（新增 ${s.added}、更新 ${s.updated}、未变 ${s.unchanged}、移除 ${s.removed}）${s.warnings[0] ? `。提醒：${s.warnings[0]}` : ""}`
            : `已关闭本课活来源挂载，清理了 ${s.removed} 条工作区镜像（原 Obsidian 笔记完好无损）。`,
        )
      }
      notifyCourseMountChange(notebookId, changingVault || !mountEnabled ? binding?.vault_id : undefined)
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存并挂载失败")
    } finally {
      setSaving(false)
    }
  }

  const handleQuickRescan = async () => {
    if (!binding || saving) return
    setSaving(true)
    setError(null)
    try {
      const res = await scanCourseObsidianMount(notebookId)
      setBinding(res.binding)
      setSelectedVaultId(res.binding.vault_id)
      setMountMode(res.binding.mount_mode)
      setMountValue(res.binding.mount_value)
      setMountEnabled(res.binding.mount_enabled)
      const s = res.scan
      setNotice(
        `${s.scan_complete === false ? "扫描未完整，已保留本库既有挂载" : "已增量刷新"}。`
        + `共命中 ${s.matched_count} 篇（新增 ${s.added}、更新 ${s.updated}、未变 ${s.unchanged}、移除 ${s.removed}）。`
        + (s.warnings[0] ? `提醒：${s.warnings[0]}` : ""),
      )
      notifyCourseMountChange(notebookId, res.binding.vault_id !== binding.vault_id ? binding.vault_id : undefined)
    } catch (err) {
      setError(err instanceof Error ? err.message : "增量刷新失败")
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="sn-obs-modal-backdrop" onClick={onClose} data-testid="obsidian-mount-dialog">
      <div className="sn-obs-modal" role="dialog" aria-label="挂载 Obsidian 活来源" onClick={(e) => e.stopPropagation()}>
        <div className="sn-obs-modal-head">
          <div className="sn-obs-modal-head-title">
            <BookMarked size={16} style={{ color: "var(--sn-accent)" }} />
            <span>挂载 Obsidian 活来源 · {notebookTitle}</span>
          </div>
          <button type="button" className="sn-book-icon-btn" aria-label="关闭" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div className="sn-obs-modal-body">
          {error && <div className="sn-obs-alert is-err">{error}</div>}
          {notice && <div className="sn-obs-alert is-ok">{notice}</div>}

          {loading ? (
            <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              <Loader2 size={14} className="sn-spin" />
              <span>正在读取本机 Obsidian 笔记库…</span>
            </div>
          ) : vaults.length === 0 ? (
            <div className="sn-obs-card">
              <p style={{ margin: 0, fontSize: 13, lineHeight: 1.6, color: "var(--sn-ink)" }}>
                尚未绑定任何本机 Obsidian 笔记库。请先在「设置 → Obsidian 融合」中添加笔记库目录。
              </p>
              {onOpenObsidianSettings && (
                <div>
                  <Button
                    type="button"
                    size="sm"
                    variant="default"
                    onClick={() => {
                      onClose()
                      onOpenObsidianSettings()
                    }}
                  >
                    <Settings size={13} />
                    <span>前往设置绑定笔记库</span>
                  </Button>
                </div>
              )}
            </div>
          ) : (
            <>
              <label className="sn-obs-field">
                <span>选择 Obsidian 笔记库</span>
                <Choice
                  className="sn-obs-select"
                  disabled={saving}
                  value={selectedVaultId}
                  onChange={(e) => setSelectedVaultId(e.target.value)}
                  data-testid="obsidian-mount-vault-select"
                >
                  {vaults.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.name}（{v.note_count} 篇）
                    </option>
                  ))}
                </Choice>
              </label>

              <label className="sn-obs-check-row">
                <input
                  type="checkbox"
                  disabled={saving}
                  checked={mountEnabled}
                  onChange={(e) => setMountEnabled(e.target.checked)}
                  data-testid="obsidian-mount-enabled-checkbox"
                />
                <span>启用只读活来源挂载（参与本课联合检索与 [[双链]] 1 跳扩召回，绝不改写原笔记）</span>
              </label>

              {mountEnabled && (
                <>
                  <div className="sn-obs-field">
                    <span>挂载筛选方式</span>
                    <div className="sn-obs-seg" role="radiogroup" aria-label="挂载方式">
                      {(
                        [
                          { id: "folder", label: "按子文件夹（推荐）" },
                          { id: "tag", label: "按 #标签" },
                          { id: "moc", label: "按总览笔记 MOC" },
                        ] as const
                      ).map((opt) => (
                        <button
                          key={opt.id}
                          type="button"
                          role="radio"
                          disabled={saving}
                          aria-checked={mountMode === opt.id}
                          className={`sn-obs-seg-btn${mountMode === opt.id ? " is-active" : ""}`}
                          onClick={() => {
                            setMountMode(opt.id)
                            setMountValue("")
                          }}
                          data-testid={`obsidian-mount-mode-${opt.id}`}
                        >
                          {opt.label}
                        </button>
                      ))}
                    </div>
                  </div>

                  <label className="sn-obs-field">
                    <span>
                      {mountMode === "folder"
                        ? "库内子文件夹相对路径（留空表示整库，建议限定本课目录）"
                        : mountMode === "tag"
                          ? "筛选标签（支持层级前缀，如 数据库 或 #数据库/事务）"
                          : "入口索引笔记 MOC（自动拉取该笔记及其 [[双链]] 指向的笔记）"}
                    </span>
                    <input
                      type="text"
                      className="sn-obs-input"
                      placeholder={
                        mountMode === "folder"
                          ? "例如：大学课程/数据库"
                          : mountMode === "tag"
                            ? "例如：数据库"
                            : "例如：课程索引/数据库MOC.md"
                      }
                      disabled={saving}
                      value={mountValue}
                      onChange={(e) => setMountValue(e.target.value)}
                      data-testid="obsidian-mount-value-input"
                    />
                  </label>

                  {loadingStruct ? (
                    <span style={{ fontSize: 12, color: "var(--sn-ink-muted)" }}>正在扫描库内目录与标签…</span>
                  ) : structure ? (
                    <div className="sn-obs-field">
                      <span>快捷点选（来自「{structure.vault_name}」）</span>
                      <div className="sn-obs-chip-wrap">
                        {mountMode === "folder" &&
                          structure.folders.map((f) => (
                            <button
                              key={f}
                              type="button"
                              className={`sn-obs-chip${mountValue === f ? " is-active" : ""}`}
                              disabled={saving}
                              onClick={() => setMountValue(f)}
                            >
                              {f}
                            </button>
                          ))}
                        {mountMode === "tag" &&
                          structure.tags.map((t) => (
                            <button
                              key={t.tag}
                              type="button"
                              className={`sn-obs-chip${mountValue.replace(/^#/, "") === t.tag ? " is-active" : ""}`}
                              disabled={saving}
                              onClick={() => setMountValue(t.tag)}
                            >
                              #{t.tag} ({t.count})
                            </button>
                          ))}
                        {mountMode === "moc" &&
                          structure.notes.slice(0, 60).map((n) => (
                            <button
                              key={n}
                              type="button"
                              className={`sn-obs-chip${mountValue === n ? " is-active" : ""}`}
                              disabled={saving}
                              onClick={() => setMountValue(n)}
                            >
                              {n}
                            </button>
                          ))}
                      </div>
                    </div>
                  ) : null}
                </>
              )}

              {changingVault && (
                <div className="sn-obs-alert" role="status">
                  切换笔记库会移除原库挂载的资料，重置同步目录和模块，并关闭自动同步和复制原件。
                </div>
              )}
              {!changingVault && binding && binding.mounted_notes.length > 0 && (
                <div className="sn-obs-preview-box">
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                    <strong style={{ fontSize: 12 }}>当前已挂载笔记（{binding.mounted_notes.length} 篇）</strong>
                    <Button type="button" size="sm" variant="outline" disabled={saving || Boolean(filterChanged)} onClick={() => void handleQuickRescan()}>
                      <RefreshCw size={12} className={saving ? "sn-spin" : ""} />
                      <span>增量刷新</span>
                    </Button>
                  </div>
                  <div className="sn-obs-preview-list">
                    {binding.mounted_notes.slice(0, 20).map((item) => (
                      <div key={item.source_id} className="sn-obs-preview-row">
                        <span className="sn-obs-preview-path sn-mono">{item.rel_path}</span>
                        <a href={item.obsidian_uri} className="sn-obs-open-btn" title="在 Obsidian 中打开编辑">
                          <ExternalLink size={11} />
                          <span>打开</span>
                        </a>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        <div className="sn-obs-modal-foot">
          <span style={{ fontSize: 11.5, color: "var(--sn-ink-muted)" }}>
            单一事实源：只读挂载，修改请在 Obsidian 内进行
          </span>
          <div style={{ display: "flex", gap: 8 }}>
            <Button type="button" size="sm" variant="outline" onClick={onClose}>
              关闭
            </Button>
            {vaults.length > 0 && (
              <Button
                type="button"
                size="sm"
                variant="default"
                disabled={!selectedVaultId || saving}
                onClick={() => void handleSaveAndScan()}
                data-testid="obsidian-mount-save-btn"
              >
                {saving ? <Loader2 size={13} className="sn-spin" /> : null}
                <span>{mountEnabled ? "保存并扫描挂载" : "保存配置"}</span>
              </Button>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
