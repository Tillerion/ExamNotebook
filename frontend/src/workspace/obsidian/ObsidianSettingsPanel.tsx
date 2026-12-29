import { useCallback, useEffect, useState } from "react"
import { BookMarked, FolderOpen, Loader2, Plus, RefreshCw, Trash2 } from "lucide-react"
import { Button } from "../../components/ui/button"
import { SettingSection, SettingSwitch } from "../components"
import { notifyVaultChange } from "../sources/sourceCache"
import {
  createObsidianVault,
  deleteObsidianVault,
  listObsidianVaults,
  patchObsidianVault,
  pickObsidianVaultDirectory,
  type ObsidianVaultItem,
} from "./obsidianApi"
import "./obsidian.css"

export function ObsidianSettingsPanel() {
  const [vaults, setVaults] = useState<ObsidianVaultItem[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [picking, setPicking] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [nameDraft, setNameDraft] = useState("")
  const [pathDraft, setPathDraft] = useState("")
  const [defaultSubdirDraft, setDefaultSubdirDraft] = useState("ExamNotebook")

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await listObsidianVaults()
      setVaults(res.vaults)
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载 Obsidian 笔记库配置失败")
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  const handlePickFolder = async () => {
    if (picking) return
    setPicking(true)
    setError(null)
    try {
      const picked = await pickObsidianVaultDirectory()
      if (picked) {
        setPathDraft(picked)
        if (!nameDraft.trim()) {
          const seg = picked.replace(/[\\/]+$/, "").split(/[\\/]/).pop()
          if (seg) setNameDraft(seg)
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法打开本机文件夹选择器，请手动填写路径")
    } finally {
      setPicking(false)
    }
  }

  const handleCreate = async () => {
    if (!pathDraft.trim() || saving) return
    setSaving(true)
    setError(null)
    setNotice(null)
    try {
      const created = await createObsidianVault({
        name: nameDraft.trim(),
        root_path: pathDraft.trim(),
        default_sync_subdir: defaultSubdirDraft.trim() || "ExamNotebook",
      })
      setVaults((prev) => [...prev, created])
      setNameDraft("")
      setPathDraft("")
      setNotice(`已绑定本机 Obsidian 笔记库「${created.name}」（共发现 ${created.note_count} 篇 Markdown 笔记）。`)
    } catch (err) {
      setError(err instanceof Error ? err.message : "绑定笔记库失败")
    } finally {
      setSaving(false)
    }
  }

  const handleToggleEnabled = async (vault: ObsidianVaultItem) => {
    if (saving) return
    setSaving(true)
    setError(null)
    try {
      const updated = await patchObsidianVault(vault.id, { enabled: !vault.enabled })
      setVaults((prev) => prev.map((v) => (v.id === vault.id ? updated : v)))
      notifyVaultChange(updated.enabled ? undefined : vault.id)
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新状态失败")
    } finally {
      setSaving(false)
    }
  }

  const handleDelete = async (vault: ObsidianVaultItem) => {
    if (
      !window.confirm(
        `确定解除绑定「${vault.name}」吗？只会移除 ExamNotebook 里的挂载记录，绝不会删除你 Obsidian 里的任何原始笔记文件。`,
      )
    ) {
      return
    }
    setError(null)
    setNotice(null)
    try {
      await deleteObsidianVault(vault.id)
      notifyVaultChange(vault.id)
      setVaults((prev) => prev.filter((v) => v.id !== vault.id))
      setNotice(`已解除绑定「${vault.name}」，你的本地笔记库原文件未受任何影响。`)
    } catch (err) {
      setError(err instanceof Error ? err.message : "解绑失败")
    }
  }

  return (
    <div className="sn-obs-panel sn-setting-page" data-testid="obsidian-settings-panel">
      <div className="sn-obs-head">
        <h3>Obsidian 本地笔记库融合</h3>
        <p>
          无需插件即可只读挂载笔记参与检索，并将教材、试卷、错题（.base）、导图（.canvas）与闪卡增量沉淀回库，自动保留手写批注区。
        </p>
      </div>

      {error && (
        <div className="sn-obs-alert is-err" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="sn-obs-alert is-ok" role="status">
          {notice}
        </div>
      )}

      <SettingSection
        title="绑定新笔记库"
        description="选择本机 Obsidian 根目录并设置默认沉淀子目录"
      >
        <div className="sn-obs-form-grid">
          <label className="sn-obs-field">
            <span>笔记库根目录（本机绝对路径）</span>
            <div className="sn-obs-input-row">
              <input
                type="text"
                className="sn-obs-input"
                placeholder="例如：D:\Obsidian\MyStudyVault"
                value={pathDraft}
                onChange={(e) => setPathDraft(e.target.value)}
                data-testid="obsidian-vault-path-input"
              />
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={picking}
                onClick={() => void handlePickFolder()}
                data-testid="obsidian-pick-dir-btn"
              >
                {picking ? <Loader2 size={13} className="sn-spin" /> : <FolderOpen size={13} />}
                <span>选择文件夹</span>
              </Button>
            </div>
          </label>

          <div className="sn-obs-two-col">
            <label className="sn-obs-field">
              <span>显示名称（与库名一致便于跳转）</span>
              <input
                type="text"
                className="sn-obs-input"
                placeholder="留空自动使用文件夹名"
                value={nameDraft}
                onChange={(e) => setNameDraft(e.target.value)}
                data-testid="obsidian-vault-name-input"
              />
            </label>
            <label className="sn-obs-field">
              <span>默认沉淀根目录（库内相对路径）</span>
              <input
                type="text"
                className="sn-obs-input"
                placeholder="ExamNotebook"
                value={defaultSubdirDraft}
                onChange={(e) => setDefaultSubdirDraft(e.target.value)}
                data-testid="obsidian-vault-subdir-input"
              />
            </label>
          </div>

          <div className="sn-obs-form-actions">
            <Button
              type="button"
              size="sm"
              variant="default"
              disabled={!pathDraft.trim() || saving}
              onClick={() => void handleCreate()}
              data-testid="obsidian-add-vault-btn"
            >
              {saving ? <Loader2 size={13} className="sn-spin" /> : <Plus size={13} />}
              <span>绑定本地笔记库</span>
            </Button>
          </div>
        </div>
      </SettingSection>

      <SettingSection
        title={`已绑定的本地笔记库（${vaults.length}）`}
        description="启用开关立即生效；解绑不会删除 Obsidian 原文件"
        action={
          <Button type="button" size="sm" variant="outline" disabled={loading} onClick={() => void load()}>
            <RefreshCw size={12.5} className={loading ? "sn-spin" : ""} />
            <span>刷新</span>
          </Button>
        }
      >
        {loading ? (
          <p className="sn-obs-muted-note">正在检查本机笔记库…</p>
        ) : vaults.length === 0 ? (
          <p className="sn-obs-muted-note">
            还没有绑定任何 Obsidian 笔记库。绑定后即可在左侧「来源」挂载活笔记，或在右侧工作台一键同步课程成果。
          </p>
        ) : (
          <div className="sn-obs-vault-list" data-testid="obsidian-vault-list">
            {vaults.map((vault) => (
              <div key={vault.id} className="sn-obs-vault-row" data-testid={`obsidian-vault-row-${vault.id}`}>
                <div className="sn-obs-vault-info">
                  <div className="sn-obs-vault-title-line">
                    <BookMarked size={14} style={{ color: "var(--sn-accent)" }} />
                    <strong>{vault.name}</strong>
                    {!vault.exists ? (
                      <span className="sn-obs-pill is-warn">目录不存在</span>
                    ) : vault.is_obsidian_vault ? (
                      <span className="sn-obs-pill">Obsidian 库</span>
                    ) : (
                      <span className="sn-obs-pill is-muted">普通笔记目录</span>
                    )}
                    {!vault.enabled && <span className="sn-obs-pill is-muted">已停用</span>}
                  </div>
                  <div className="sn-obs-vault-path sn-mono">{vault.root_path}</div>
                  <div className="sn-obs-vault-meta">
                    <span>Markdown 笔记：{vault.note_count} 篇</span>
                    <span>已绑课程：{vault.bound_courses_count} 门</span>
                    <span>默认沉淀：{vault.default_sync_subdir}/&lt;课程名&gt;</span>
                  </div>
                </div>
                <div className="sn-obs-vault-ops">
                  <SettingSwitch
                    checked={vault.enabled}
                    disabled={saving}
                    aria-label={vault.enabled ? `停用笔记库 ${vault.name}` : `启用笔记库 ${vault.name}`}
                    title={vault.enabled ? "停用该笔记库" : "启用该笔记库"}
                    testId={`obsidian-vault-switch-${vault.id}`}
                    onChange={() => void handleToggleEnabled(vault)}
                  />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    disabled={saving}
                    aria-label="解绑笔记库"
                    onClick={() => void handleDelete(vault)}
                    data-testid={`obsidian-delete-vault-${vault.id}`}
                  >
                    <Trash2 size={13} />
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </SettingSection>
    </div>
  )
}
