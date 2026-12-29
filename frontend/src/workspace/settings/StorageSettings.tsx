import { useCallback, useEffect, useId, useRef, useState } from "react"
import {
  existingWorkspace,
  describePreviewSubdirectory,
  fetchStorageSettings,
  formatByteLimit,
  migrateStorageDirectory,
  pickStorageDirectory,
  previewStorageMigration,
  StorageApiError,
  runStorageDirectoryAction,
  type StoragePreviewResult,
  type StorageSettingsData,
} from "./storageApi"
import { ExistingWorkspace } from "./ExistingWorkspace"
import "./storage-settings.css"

export type { StorageSettingsData } from "./storageApi"

export interface StorageSettingsProps {
  useExisting?: boolean
  hasEdits?: () => boolean
  confirmDraftDiscard?: () => boolean
  onChanged?: (settings: StorageSettingsData) => void
}

interface VerifiedPreview extends StoragePreviewResult {
  inputPath: string
}

function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === "AbortError") ||
    (error instanceof Error && error.name === "AbortError")
  )
}

export function StorageSettings({ onChanged, confirmDraftDiscard, useExisting, hasEdits = () => false }: StorageSettingsProps) {
  const [mode, setMode] = useState<"open" | "copy" | "migrate">(useExisting ? "copy" : "migrate")
  const [committing, setCommitting] = useState(false)
  const pending = useRef<HTMLDivElement>(null)
  const inputId = useId()
  const errorId = useId()
  const mountedRef = useRef(true)
  const previewSeqRef = useRef(0)
  const previewAbortRef = useRef<AbortController | null>(null)
  const pickAbortRef = useRef<AbortController | null>(null)

  const [settings, setSettings] = useState<StorageSettingsData | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [reloadNonce, setReloadNonce] = useState(0)

  const [targetPath, setTargetPath] = useState("")
  const [validationError, setValidationError] = useState<string | null>(null)
  const [picking, setPicking] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [preview, setPreview] = useState<VerifiedPreview | null>(null)
  const [migrating, setMigrating] = useState(false)
  const [migrateError, setMigrateError] = useState<string | null>(null)
  const [migrateSuccess, setMigrateSuccess] = useState<string | null>(null)
  const [directoryAction, setDirectoryAction] = useState<"open" | "course-files">()
  const [filesPath, setFilesPath] = useState<string>()
  const [directoryError, setDirectoryError] = useState<string>()

  useEffect(() => {
    if (settings?.pending_path) pending.current?.scrollIntoView({ block: "nearest" })
  }, [settings?.pending_path])

  async function undoSwitch(path: string) {
    setCommitting(true)
    setMigrateError(null)
    try {
      setSettings(await existingWorkspace("cancel", { path }))
      setMigrateSuccess("已撤销切换。现有目录和已生成的副本均保留。")
    } catch (error) {
      setMigrateError(error instanceof StorageApiError ? error.message : "请重新打开存储设置核对切换状态。")
    } finally {
      setCommitting(false)
    }
  }

  async function handleDirectoryAction(action: "open" | "course-files") {
    setDirectoryAction(action)
    setDirectoryError(undefined)
    try {
      const result = await runStorageDirectoryAction(action)
      if (action === "course-files" && mountedRef.current) setFilesPath(result.path)
    } catch (error) {
      if (mountedRef.current) setDirectoryError(error instanceof Error ? error.message : "存储操作未完成")
    } finally {
      if (mountedRef.current) setDirectoryAction(undefined)
    }
  }

  const invalidatePreview = useCallback(() => {
    previewSeqRef.current += 1
    if (previewAbortRef.current) {
      previewAbortRef.current.abort()
      previewAbortRef.current = null
    }
    setPreviewing(false)
    setPreview(null)
  }, [])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      previewSeqRef.current += 1
      previewAbortRef.current?.abort()
      previewAbortRef.current = null
      pickAbortRef.current?.abort()
      pickAbortRef.current = null
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setLoadError(null)

    fetchStorageSettings(controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return
        setSettings(data)
        setTargetPath(data.path)
        setLoading(false)
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return
        setLoadError(
          err instanceof Error && err.message
            ? err.message
            : "无法连接本地服务，读取存储设置失败。",
        )
        setLoading(false)
      })

    return () => {
      controller.abort()
    }
  }, [reloadNonce])

  const trimmedTarget = targetPath.trim()
  const isSameAsCurrent = settings !== null && trimmedTarget === settings.path
  const isDifferentFromDefault =
    settings !== null && trimmedTarget !== settings.default_path

  const activePreview =
    preview !== null &&
    settings !== null &&
    preview.inputPath === trimmedTarget &&
    preview.current_path === settings.path
      ? preview
      : null

  const handleTargetChange = useCallback(
    (nextPath: string) => {
      setTargetPath(nextPath)
      invalidatePreview()
      setValidationError(null)
      setMigrateError(null)
      setMigrateSuccess(null)
    },
    [invalidatePreview],
  )

  const handlePickDirectory = useCallback(async () => {
    if (picking || migrating || previewing) return
    invalidatePreview()
    setValidationError(null)
    setMigrateError(null)
    setMigrateSuccess(null)
    setPicking(true)

    const controller = new AbortController()
    pickAbortRef.current = controller

    try {
      const result = await pickStorageDirectory(controller.signal)
      if (!mountedRef.current || controller.signal.aborted) return
      if (result.path !== null) {
        setTargetPath(result.path)
      }
    } catch (err: unknown) {
      if (!mountedRef.current || isAbortError(err)) return
      setMigrateError(
        err instanceof Error && err.message
          ? err.message
          : "无法打开文件夹选择器，请手动输入目标路径。",
      )
    } finally {
      if (pickAbortRef.current === controller) {
        pickAbortRef.current = null
      }
      if (mountedRef.current) {
        setPicking(false)
      }
    }
  }, [invalidatePreview, migrating, picking, previewing])

  const handleRequestPreview = useCallback(
    async (event: React.FormEvent<HTMLFormElement>) => {
      event.preventDefault()
      if (picking || migrating || previewing) return

      setMigrateError(null)
      setMigrateSuccess(null)

      if (!trimmedTarget) {
        invalidatePreview()
        setValidationError("请输入目标目录路径。")
        return
      }
      if (settings && trimmedTarget === settings.path) {
        invalidatePreview()
        setValidationError("目标目录与当前目录相同，无需迁移。")
        return
      }

      setValidationError(null)
      invalidatePreview()
      const requestSeq = previewSeqRef.current
      const controller = new AbortController()
      previewAbortRef.current = controller
      setPreviewing(true)

      try {
        const result = await previewStorageMigration(
          { path: trimmedTarget },
          controller.signal,
        )
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          previewSeqRef.current !== requestSeq
        ) {
          return
        }
        setPreview({
          ...result,
          inputPath: trimmedTarget,
        })
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          isAbortError(err) ||
          previewSeqRef.current !== requestSeq
        ) {
          return
        }
        setPreview(null)
        setMigrateError(
          err instanceof Error && err.message
            ? err.message
            : "目标目录预检失败，请检查路径后重试。",
        )
      } finally {
        if (previewAbortRef.current === controller) {
          previewAbortRef.current = null
        }
        if (mountedRef.current && previewSeqRef.current === requestSeq) {
          setPreviewing(false)
        }
      }
    },
    [invalidatePreview, migrating, picking, previewing, settings, trimmedTarget],
  )

  const handleConfirmMigrate = useCallback(async () => {
    if (!activePreview || migrating || picking || previewing) return
    if (confirmDraftDiscard && !confirmDraftDiscard()) return
    setMigrating(true)
    setMigrateError(null)
    setMigrateSuccess(null)

    try {
      const updated = await migrateStorageDirectory(
        activePreview.path,
        activePreview.current_path,
      )
      if (!mountedRef.current) return

      invalidatePreview()
      setSettings(updated)
      setTargetPath(updated.path)
      setMigrateSuccess("数据目录已完成迁移并切换，旧目录文件已保留。")
      setFilesPath(undefined)
      onChanged?.(updated)
    } catch (err: unknown) {
      if (!mountedRef.current) return
      const msg =
        err instanceof Error && err.message
          ? err.message
          : "数据目录迁移失败，原目录保持不变。"
      invalidatePreview()
      setMigrateError(msg)
      if (err instanceof StorageApiError && err.code === "storage_root_changed") {
        fetchStorageSettings()
          .then((latest) => {
            if (!mountedRef.current) return
            setSettings(latest)
            onChanged?.(latest)
          })
          .catch(() => {
            // Keep the 409 error visible even if background refresh fails.
          })
      }
    } finally {
      if (mountedRef.current) {
        setMigrating(false)
      }
    }
  }, [activePreview, confirmDraftDiscard, invalidatePreview, migrating, onChanged, picking, previewing])

  if (loading) {
    return (
      <section className="sn-storage sn-setting-page" aria-label="存储设置">
        <div className="sn-storage-state" role="status">
          <span className="sn-storage-spinner" aria-hidden="true" />
          <span>正在读取存储设置…</span>
        </div>
      </section>
    )
  }

  if (loadError || !settings) {
    return (
      <section className="sn-storage sn-setting-page" aria-label="存储设置">
        <div className="sn-storage-alert sn-storage-alert-error" role="alert">
          <p>{loadError ?? "未能读取存储设置。"}</p>
          <button
            type="button"
            className="sn-storage-btn sn-storage-btn-secondary"
            onClick={() => setReloadNonce((n) => n + 1)}
          >
            重新加载
          </button>
        </div>
      </section>
    )
  }

  const subdirNote = activePreview
    ? describePreviewSubdirectory(activePreview)
    : null

  return (
    <section className="sn-storage sn-setting-page" aria-label="存储设置">
      <dl className="sn-storage-summary">
        <div className="sn-storage-row">
          <dt>当前数据目录</dt>
          <dd className="sn-storage-mono" data-testid="storage-current-path">
            {settings.path}
          </dd>
        </div>
        <div className="sn-storage-row">
          <dt>{settings.previous_path ? "上次目录" : "默认目录"}</dt>
          <dd className="sn-storage-mono">{settings.previous_path || settings.default_path}</dd>
        </div>
        <div className="sn-storage-row">
          <dt>单文件上传上限</dt>
          <dd className="sn-storage-mono">
            {formatByteLimit(settings.max_upload_bytes)}
          </dd>
        </div>
      </dl>

      {settings.switch_error && <div className="sn-storage-alert sn-storage-alert-error" role="alert">{settings.switch_error}</div>}
      {settings.pending_path ? (
        <div className="sn-storage-confirm" role="status" ref={pending}>
          <h3 className="sn-storage-confirm-title">已安排切换 · 重启后启用</h3>
          <code className="sn-storage-mono">{settings.pending_path}</code>
          <p className="sn-storage-hint">当前仍使用上方目录。保存编辑后完全退出并重新启动应用。浏览器版需重启本地服务并重新打开页面。切回时选「打开已有工作区」并填入上次目录。</p>
          <div className="sn-storage-actions">
            <button type="button" className="sn-storage-btn sn-storage-btn-secondary" disabled={committing}
              onClick={() => void undoSwitch(settings.pending_path!)}>撤销切换并保留文件</button>
          </div>
        </div>
      ) : <>
        <div className="sn-storage-modes" role="group" aria-label="工作区操作">
          {([["open", "打开已有工作区"], ["copy", "复制为独立副本"], ["migrate", "迁移当前工作区"]] as const).map(([key, label]) =>
            <button key={key} type="button" aria-pressed={mode === key}
              disabled={committing || migrating || picking || !!directoryAction} onClick={() => {
                if (mode === key) return
                invalidatePreview()
                setMode(key)
                setMigrateSuccess(null)
                setMigrateError(null)
              }}>{label}</button>)}
        </div>
        {mode !== "migrate" ? (
          <ExistingWorkspace settings={settings} action={mode} update={setSettings} hasEdits={hasEdits}
            committing={committing} setCommitting={setCommitting}/>
        ) : <>
      <p className="sn-storage-hint">把当前工作区迁到新位置，校验后立即切换，旧目录保留。桌面版请随后重启。</p>
      <form
        className="sn-storage-form"
        onSubmit={(event) => void handleRequestPreview(event)}
        noValidate
      >
        <div className="sn-storage-field-head">
          <label htmlFor={inputId} className="sn-storage-label">
            目标数据目录
          </label>
          {isDifferentFromDefault && (
            <button
              type="button"
              className="sn-storage-link-btn"
              disabled={migrating || picking || previewing}
              onClick={() => handleTargetChange(settings.default_path)}
            >
              填入默认路径
            </button>
          )}
        </div>

        <div className="sn-storage-input-row">
          <input
            id={inputId}
            type="text"
            className="sn-storage-input"
            value={targetPath}
            disabled={migrating || picking}
            onChange={(e) => handleTargetChange(e.target.value)}
            placeholder="例如 D:\ExamNotebookData"
            aria-invalid={validationError ? "true" : undefined}
            aria-describedby={validationError ? errorId : undefined}
            spellCheck={false}
            autoComplete="off"
          />
          <button
            type="button"
            className="sn-storage-btn sn-storage-btn-secondary sn-storage-pick-btn"
            disabled={migrating || picking || previewing}
            onClick={() => void handlePickDirectory()}
          >
            {picking ? "选择中…" : "选择文件夹"}
          </button>
        </div>

        {validationError && (
          <p id={errorId} className="sn-storage-field-error" role="alert">
            {validationError}
          </p>
        )}

        {!activePreview && !migrating && (
          <div className="sn-storage-actions">
            <button
              type="submit"
              className="sn-storage-btn sn-storage-btn-primary"
              disabled={!trimmedTarget || isSameAsCurrent || picking || previewing}
            >
              {previewing ? "正在检查目录…" : "迁移数据目录"}
            </button>
            {previewing ? (
              <button
                type="button"
                className="sn-storage-btn sn-storage-btn-secondary"
                onClick={invalidatePreview}
              >
                取消
              </button>
            ) : (
              <button
                type="button"
                className="sn-storage-btn sn-storage-btn-ghost"
                disabled={picking}
                onClick={() => {
                  invalidatePreview()
                  setTargetPath(settings.path)
                  setValidationError(null)
                  setMigrateError(null)
                  setMigrateSuccess(null)
                  setReloadNonce((n) => n + 1)
                }}
              >
                刷新状态
              </button>
            )}
          </div>
        )}
      </form>

      {picking && (
        <div className="sn-storage-alert sn-storage-alert-busy" role="status">
          <span className="sn-storage-spinner" aria-hidden="true" />
          <span>正在等待系统文件夹选择器，取消不会改动当前路径或数据…</span>
        </div>
      )}

      {activePreview && (
        <div
          className="sn-storage-confirm"
          role="region"
          aria-label="确认迁移影响"
        >
          <h3 className="sn-storage-confirm-title">确认迁移数据目录</h3>
          <div className="sn-storage-diff">
            <div>
              <span className="sn-storage-diff-label">原目录</span>
              <code
                className="sn-storage-mono"
                data-testid="storage-preview-current"
              >
                {activePreview.current_path}
              </code>
            </div>
            <div>
              <span className="sn-storage-diff-label">新目录</span>
              <code
                className="sn-storage-mono"
                data-testid="storage-preview-target"
              >
                {activePreview.path}
              </code>
            </div>
          </div>
          {subdirNote && (
            <p className="sn-storage-subdir-note" data-testid="storage-subdir-note">
              {subdirNote}
            </p>
          )}
          <ul className="sn-storage-effects">
            <li>将复制数据库快照、全部资料原件、课程文件和播客至新目录并逐项校验。</li>
            <li>沿用当前环境的加密模型配置，不迁移登录会话或主密钥。</li>
            <li>迁移期间暂停写入，成功后切换新目录，旧目录文件不会被删除。切回时选择「打开已有工作区」。</li>
          </ul>
          <div className="sn-storage-actions">
            <button
              type="button"
              className="sn-storage-btn sn-storage-btn-primary"
              disabled={migrating || picking}
              onClick={() => void handleConfirmMigrate()}
            >
              {migrating ? "正在迁移…" : "确认并开始迁移"}
            </button>
            <button
              type="button"
              className="sn-storage-btn sn-storage-btn-secondary"
              disabled={migrating}
              onClick={invalidatePreview}
            >
              取消
            </button>
          </div>
        </div>
      )}

      {migrating && (
        <div className="sn-storage-alert sn-storage-alert-busy" role="status">
          <span className="sn-storage-spinner" aria-hidden="true" />
          <span>正在复制并校验数据目录，完成前原目录保持有效…</span>
        </div>
      )}

        </>}
      </>}
      {migrateError && (
        <div className="sn-storage-alert sn-storage-alert-error" role="alert">
          <p>{migrateError}</p>
        </div>
      )}

      {migrateSuccess && !settings.pending_path && (
        <div className="sn-storage-alert sn-storage-alert-success" role="status">
          <p>{migrateSuccess}</p>
        </div>
      )}
      <section className="sn-storage-content-locations" aria-label="工作区内容位置">
        <dl className="sn-storage-summary">
          <div className="sn-storage-row"><dt>来源原件与附件</dt><dd><code>originals/</code> · 上传的资料与笔记来源副本</dd></div>
          <div className="sn-storage-row"><dt>对话和学习数据</dt><dd><code>workspace.sqlite3</code> · 对话、截图、笔记、Forge 成果和学习进度</dd></div>
          <div className="sn-storage-row"><dt>课程文件与 PDF</dt><dd><code>course-files/</code> · 可读副本与已经下载的 Forge PDF</dd></div>
        </dl>
        <div className="sn-storage-content-actions">
          <button type="button" className="sn-btn sn-btn-outline" disabled={committing || migrating || Boolean(directoryAction)}
            onClick={() => void handleDirectoryAction("open")}>打开数据目录</button>
          <button type="button" className="sn-btn sn-btn-outline" disabled={committing || migrating || Boolean(directoryAction)}
            onClick={() => void navigator.clipboard.writeText(settings.path).catch(() => setDirectoryError("请选中并手动复制路径。"))}>复制路径</button>
          <button type="button" className="sn-btn sn-btn-outline" disabled={committing || migrating || Boolean(directoryAction)}
            onClick={() => void handleDirectoryAction("course-files")}>
            {directoryAction === "course-files" ? "正在生成…" : "生成课程文件"}
          </button>
        </div>
        {filesPath && <p role="status">已生成课程文件 <span className="sn-storage-mono" data-testid="storage-course-files-result">{filesPath}</span></p>}
        {directoryError && <p role="alert">{directoryError}</p>}
      </section>
    </section>
  )
}
