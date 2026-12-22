import { Choice } from "./../Choice"
import { useEffect, useState } from "react"
import { BookMarked, CheckCircle2, Eye, Loader2, Settings, UploadCloud, X } from "lucide-react"
import { Button } from "../../components/ui/button"
import {
  getCourseObsidianBinding,
  listObsidianVaults,
  previewCourseObsidianSync,
  runCourseObsidianSync,
  upsertCourseObsidianBinding,
  type ObsidianCourseBinding,
  type ObsidianMistakeGranularity,
  type ObsidianSyncPreviewResponse,
  type ObsidianVaultItem,
} from "./obsidianApi"
import { notifyCourseMountChange } from "../sources/sourceCache"
import "./obsidian.css"

export interface ObsidianSyncDialogProps {
  notebookId: string
  notebookTitle: string
  onClose: () => void
  onOpenObsidianSettings?: () => void
}

const STATUS_LABELS: Record<string, string> = {
  create: "新增",
  update: "更新",
  unchanged: "未变",
  conflict_unmanaged: "跳过（文件冲突）",
}

export function ObsidianSyncDialog({
  notebookId,
  notebookTitle,
  onClose,
  onOpenObsidianSettings,
}: ObsidianSyncDialogProps) {
  const [vaults, setVaults] = useState<ObsidianVaultItem[]>([])
  const [binding, setBinding] = useState<ObsidianCourseBinding | null>(null)
  const [moduleLabels, setModuleLabels] = useState<Record<string, string>>({})
  const [selectedVaultId, setSelectedVaultId] = useState("")
  const [customSubdir, setCustomSubdir] = useState("")
  const [autoSync, setAutoSync] = useState(false)
  const [copyOriginals, setCopyOriginals] = useState(false)
  const [mistakeGranularity, setMistakeGranularity] = useState<ObsidianMistakeGranularity>("per_item")
  const [defaultModules, setDefaultModules] = useState<Record<string, boolean>>({})
  const [syncModules, setSyncModules] = useState<Record<string, boolean>>({})

  const [loading, setLoading] = useState(true)
  const [previewing, setPreviewing] = useState(false)
  const [syncing, setSyncing] = useState(false)
  const [preview, setPreview] = useState<ObsidianSyncPreviewResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    setLoading(true)
    Promise.all([listObsidianVaults(), getCourseObsidianBinding(notebookId)])
      .then(([vRes, bRes]) => {
        if (!active) return
        setVaults(vRes.vaults)
        setModuleLabels(bRes.sync_module_labels)
        setDefaultModules(bRes.default_sync_modules)
        if (bRes.binding) {
          setBinding(bRes.binding)
          setSelectedVaultId(bRes.binding.vault_id)
          setCustomSubdir(bRes.binding.sync_target_subdir)
          setAutoSync(bRes.binding.auto_sync)
          setCopyOriginals(bRes.binding.copy_originals)
          setMistakeGranularity(bRes.binding.mistake_granularity)
          setSyncModules(bRes.binding.sync_modules)
        } else {
          setSyncModules(bRes.default_sync_modules)
          if (vRes.vaults.length > 0) {
            const firstEnabled = vRes.vaults.find((v) => v.enabled) ?? vRes.vaults[0]
            setSelectedVaultId(firstEnabled.id)
          }
        }
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "加载同步配置失败")
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [notebookId])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [onClose])

  const busy = previewing || syncing
  useEffect(() => {
    setPreview(null)
    setNotice(null)
    setError(null)
  }, [selectedVaultId, customSubdir, copyOriginals, autoSync, mistakeGranularity, syncModules])

  const selectVault = (id: string) => {
    const saved = binding?.vault_id === id ? binding : null
    setSelectedVaultId(id)
    setCustomSubdir(saved?.sync_target_subdir ?? "")
    setCopyOriginals(saved?.copy_originals ?? false)
    setAutoSync(saved?.auto_sync ?? false)
    setSyncModules(saved?.sync_modules ?? defaultModules)
    setMistakeGranularity(saved?.mistake_granularity ?? "per_item")
  }

  const saveBindingFirst = async () => {
    if (!selectedVaultId) return null
    const sameVault = binding?.vault_id === selectedVaultId ? binding : null
    const res = await upsertCourseObsidianBinding(notebookId, {
      vault_id: selectedVaultId,
      base_updated_at: binding?.updated_at ?? null,
      mount_mode: sameVault?.mount_mode ?? "folder",
      mount_value: sameVault?.mount_value ?? "",
      mount_enabled: sameVault?.mount_enabled ?? false,
      sync_target_subdir: customSubdir.trim(),
      auto_sync: autoSync,
      copy_originals: copyOriginals,
      mistake_granularity: mistakeGranularity,
      sync_modules: syncModules,
      scan_now: false,
    })
    setBinding(res.binding)
    if (binding && !sameVault) notifyCourseMountChange(notebookId, binding.vault_id)
    return res.binding
  }

  const handlePreview = async () => {
    if (!selectedVaultId || previewing) return
    setPreviewing(true)
    setError(null)
    setNotice(null)
    try {
      setPreview(null)
      const res = await previewCourseObsidianSync(notebookId, {
        vault_id: selectedVaultId,
        sync_target_subdir: customSubdir.trim(),
        copy_originals: copyOriginals,
        mistake_granularity: mistakeGranularity,
        sync_modules: syncModules,
      })
      setPreview(res)
    } catch (err) {
      setError(err instanceof Error ? err.message : "生成同步预览失败")
    } finally {
      setPreviewing(false)
    }
  }

  const handleRunSync = async () => {
    if (!selectedVaultId || syncing) return
    setSyncing(true)
    setError(null)
    setNotice(null)
    try {
      setPreview(null)
      const saved = await saveBindingFirst()
      if (!saved) return
      const res = await runCourseObsidianSync(notebookId, {
        vault_id: selectedVaultId,
        base_updated_at: saved.updated_at,
        sync_target_subdir: customSubdir.trim(),
        copy_originals: copyOriginals,
        mistake_granularity: mistakeGranularity,
        sync_modules: syncModules,
      })
      setBinding(res.binding)
      setPreview(res.sync)
      const c = res.sync.counts
      setNotice(
        `同步完成！目录：${res.sync.target_subdir}（新增 ${c.create}、更新 ${c.update}、未变 ${c.unchanged}${
          res.sync.preserved_user_notes_count > 0
            ? `，完整保留 ${res.sync.preserved_user_notes_count} 处手写批注区`
            : ""
        }${c.conflict_unmanaged > 0 ? `，跳过 ${c.conflict_unmanaged} 份冲突文件，保留原件` : ""}）。`,
      )
    } catch (err) {
      setError(err instanceof Error ? err.message : "同步到 Obsidian 失败")
    } finally {
      setSyncing(false)
    }
  }

  const selectedVault = vaults.find((v) => v.id === selectedVaultId)

  return (
    <div className="sn-obs-modal-backdrop" onClick={onClose} data-testid="obsidian-sync-dialog">
      <div className="sn-obs-modal" role="dialog" aria-label="同步到 Obsidian" onClick={(e) => e.stopPropagation()}>
        <div className="sn-obs-modal-head">
          <div className="sn-obs-modal-head-title">
            <BookMarked size={16} style={{ color: "var(--sn-accent)" }} />
            <span>同步课程成果到 Obsidian · {notebookTitle}</span>
          </div>
          <button type="button" className="sn-book-icon-btn" aria-label="关闭" onClick={onClose}>
            <X size={15} />
          </button>
        </div>

        <div className="sn-obs-modal-body">
          {error && <div className="sn-obs-alert is-err">{error}</div>}
          {notice && (
            <div className="sn-obs-alert is-ok" data-testid="obsidian-sync-success">
              {notice}
            </div>
          )}

          {loading ? (
            <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              <Loader2 size={14} className="sn-spin" />
              <span>正在加载同步选项…</span>
            </div>
          ) : vaults.length === 0 ? (
            <div className="sn-obs-card">
              <p style={{ margin: 0, fontSize: 13, lineHeight: 1.6 }}>
                还没有绑定本机 Obsidian 笔记库。请先前往「设置 → Obsidian 融合」绑定一个笔记库目录。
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
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                <label className="sn-obs-field">
                  <span>目标 Obsidian 笔记库</span>
                  <Choice
                    className="sn-obs-select"
                    disabled={busy}
                    value={selectedVaultId}
                    onChange={(e) => selectVault(e.target.value)}
                    data-testid="obsidian-sync-vault-select"
                  >
                    {vaults.map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.name}{v.enabled ? "" : "（已停用）"}
                      </option>
                    ))}
                  </Choice>
                </label>

                <label className="sn-obs-field">
                  <span>沉淀目标子目录（留空按课程 ID 分目录）</span>
                  <input
                    type="text"
                    className="sn-obs-input"
                    placeholder={`${selectedVault?.default_sync_subdir ?? "ExamNotebook"}/课程-${notebookId}`}
                    disabled={busy}
                    value={customSubdir}
                    onChange={(e) => setCustomSubdir(e.target.value)}
                    data-testid="obsidian-sync-subdir-input"
                  />
                </label>
              </div>

              <div className="sn-obs-field">
                <span>选择要沉淀的内容模块</span>
                <div className="sn-obs-check-grid" data-testid="obsidian-sync-modules-grid">
                  {Object.entries(moduleLabels).map(([key, label]) => (
                    <label key={key} className="sn-obs-check-row">
                      <input
                        type="checkbox"
                        disabled={busy}
                        checked={Boolean(syncModules[key])}
                        onChange={(e) =>
                          setSyncModules((prev) => ({ ...prev, [key]: e.target.checked }))
                        }
                        data-testid={`obsidian-sync-mod-${key}`}
                      />
                      <span>{label}</span>
                    </label>
                  ))}
                </div>
              </div>

              <div className="sn-obs-field">
                <span>错题本导出粒度</span>
                <div className="sn-obs-seg is-two" role="radiogroup" aria-label="错题本导出粒度">
                  <button
                    type="button"
                    disabled={busy}
                    role="radio"
                    aria-checked={mistakeGranularity === "per_item"}
                    className={`sn-obs-seg-btn${mistakeGranularity === "per_item" ? " is-active" : ""}`}
                    onClick={() => setMistakeGranularity("per_item")}
                    data-testid="obsidian-mistake-gran-per_item"
                  >
                    一题一文件 + .base 视图（推荐）
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    role="radio"
                    aria-checked={mistakeGranularity === "by_topic"}
                    className={`sn-obs-seg-btn${mistakeGranularity === "by_topic" ? " is-active" : ""}`}
                    onClick={() => setMistakeGranularity("by_topic")}
                    data-testid="obsidian-mistake-gran-by_topic"
                  >
                    按知识点合并文件
                  </button>
                </div>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                <label className="sn-obs-check-row">
                  <input
                    type="checkbox"
                    disabled={busy}
                    checked={copyOriginals}
                    onChange={(e) => setCopyOriginals(e.target.checked)}
                    data-testid="obsidian-copy-originals-checkbox"
                  />
                  <span>一并复制课程 PDF/PPT 原件进 Vault 附件目录（默认关闭，仅写链接清单省空间）</span>
                </label>
                <label className="sn-obs-check-row">
                  <input
                    type="checkbox"
                    disabled={busy}
                    checked={autoSync}
                    onChange={(e) => setAutoSync(e.target.checked)}
                    data-testid="obsidian-auto-sync-checkbox"
                  />
                  <span>开启后台自动增量同步（本课新生成试卷/报告/教材/错题后静默增量写入）</span>
                </label>
              </div>

              {binding && binding.vault_id !== selectedVaultId && (
                <div className="sn-obs-alert" role="status">
                  确认同步会将课程改绑到所选笔记库，原库挂载的资料将从课程中移除。新库需另行挂载。预览不会更改绑定。
                </div>
              )}
              {preview && (
                <div className="sn-obs-preview-box" data-testid="obsidian-sync-preview-box">
                  <div className="sn-obs-preview-summary">
                    <strong>差异预览</strong>
                    <span className="sn-obs-status-tag is-create">新增 {preview.counts.create}</span>
                    <span className="sn-obs-status-tag is-update">更新 {preview.counts.update}</span>
                    <span className="sn-obs-status-tag is-unchanged">未变 {preview.counts.unchanged}</span>
                    {preview.preserved_user_notes_count > 0 && (
                      <span className="sn-obs-pill">
                        <CheckCircle2 size={11} /> 保护手写批注 {preview.preserved_user_notes_count} 处
                      </span>
                    )}
                    {preview.counts.conflict_unmanaged > 0 && (
                      <span className="sn-obs-status-tag is-conflict_unmanaged">
                        跳过冲突 {preview.counts.conflict_unmanaged}
                      </span>
                    )}
                  </div>
                  <div className="sn-obs-preview-list">
                    {preview.items.map((item) => (
                      <div key={item.artifact_key} className="sn-obs-preview-row">
                        <span className="sn-obs-preview-path sn-mono" title={item.rel_path}>
                          {item.rel_path}
                        </span>
                        <span className={`sn-obs-status-tag is-${item.status}`}>
                          {STATUS_LABELS[item.status] ?? item.status}
                          {item.preserves_user_notes ? " · 留批注" : ""}
                        </span>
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
            只做增量沉淀，完整保留文件底部的手写批注保护区
          </span>
          <div style={{ display: "flex", gap: 8 }}>
            <Button type="button" size="sm" variant="outline" onClick={onClose}>
              关闭
            </Button>
            {vaults.length > 0 && (
              <>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!selectedVault?.enabled || busy}
                  onClick={() => void handlePreview()}
                  data-testid="obsidian-sync-preview-btn"
                >
                  {previewing ? <Loader2 size={13} className="sn-spin" /> : <Eye size={13} />}
                  <span>预览变更清单</span>
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="default"
                  disabled={!selectedVault?.enabled || busy}
                  onClick={() => void handleRunSync()}
                  data-testid="obsidian-sync-run-btn"
                >
                  {syncing ? <Loader2 size={13} className="sn-spin" /> : <UploadCloud size={13} />}
                  <span>确认同步到 Obsidian</span>
                </Button>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
