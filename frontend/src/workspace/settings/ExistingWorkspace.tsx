import { storage as scopedStorage } from "../../cloud/client"
import { useEffect, useRef, useState } from "react"
import {
  existingWorkspace, fetchStorageSettings, pickStorageDirectory, StorageApiError,
  type ExistingPreview, type ExistingRequest, type StorageSettingsData,
} from "./storageApi"

type Props = {
  action: ExistingRequest["action"]
  settings: StorageSettingsData
  update: (settings: StorageSettingsData) => void
  committing: boolean
  setCommitting: (busy: boolean) => void
  hasEdits: () => boolean
}

export function hasUnsentDraft() {
  try {
    const drafts = scopedStorage("sessionStorage")
    for (let i = 0; i < drafts.length; i++) {
      const key = drafts.key(i)
      if (key && (key.startsWith("sn.draft:") || key.startsWith("sn.pending:")) &&
          drafts.getItem(key)?.trim()) return true
    }
    return false
  } catch {
    return true
  }
}

export function ExistingWorkspace({ action, settings, update, committing, setCommitting, hasEdits }: Props) {
  const [source, setSource] = useState("")
  const [target, setTarget] = useState("")
  const [preview, setPreview] = useState<ExistingPreview>()
  const [busy, setBusy] = useState("")
  const [error, setError] = useState("")
  const request = useRef<AbortController | null>(null)
  const result = useRef<HTMLDivElement>(null)
  const copying = action === "copy"
  const data: ExistingRequest = { action, source: source.trim(), target: copying ? target.trim() : null }

  function reset() {
    request.current?.abort()
    setPreview(undefined)
    setBusy("")
    setError("")
  }

  useEffect(() => {
    reset()
    return () => request.current?.abort()
  }, [action])
  useEffect(() => {
    if (preview || error) result.current?.scrollIntoView({ block: "nearest" })
  }, [preview, error])

  async function check(kind: "source" | "target" | "preview") {
    reset()
    const controller = new AbortController()
    request.current = controller
    const { signal } = controller
    setBusy(kind)
    try {
      if (kind === "preview") {
        const info = await existingWorkspace("preview", data, signal)
        if (!signal.aborted) {
          if (info.current_path !== settings.path) throw new Error("当前目录已改变，请重新打开存储设置。")
          setPreview(info)
        }
      } else {
        const selected = await pickStorageDirectory(signal)
        if (!signal.aborted && selected.path) {
          if (kind === "source") setSource(selected.path)
          else setTarget(selected.path)
        }
      }
    } catch (err) {
      if (!signal.aborted) setError(err instanceof StorageApiError ? err.message : "检查失败，请检查本地服务后重试。")
    } finally {
      if (!signal.aborted) setBusy("")
    }
  }

  async function confirm() {
    if (!preview || committing) return
    if (hasEdits() || hasUnsentDraft()) {
      setError("请先保存笔记和资料，并妥善保存或清空未发送的对话草稿与附件，再安排重启。")
      return
    }
    setCommitting(true)
    setError("")
    try {
      update(await existingWorkspace("confirm", { ...data, confirmation: preview.confirmation }))
    } catch (err) {
      setPreview(undefined)
      setError(err instanceof StorageApiError ? err.message : "未收到确认结果，请重新打开存储设置核对，勿重复提交。")
      // A disconnected client may have missed a successful commit.
      try { update(await fetchStorageSettings()) } catch { /* Keep the warning above. */ }
    } finally {
      setCommitting(false)
    }
  }

  function field(kind: "source" | "target", label: string, value: string, change: (next: string) => void) {
    return <div className="sn-storage-field">
      <div className="sn-storage-field-head">
        <label className="sn-storage-label" htmlFor={"workspace-" + kind}>{label}</label>
        {kind === "source" && settings.previous_path && <button type="button" className="sn-storage-link-btn"
          disabled={!!busy || committing} onClick={() => { reset(); setSource(settings.previous_path!) }}>填入上次目录</button>}
      </div>
      <div className="sn-storage-input-row">
        <input className="sn-storage-input" id={"workspace-" + kind} value={value} spellCheck={false}
          autoComplete="off" disabled={committing || (!!busy && busy !== "preview")}
          placeholder={kind === "source" ? "包含 workspace.sqlite3 的目录" : "空目录或新路径"}
          onChange={e => { reset(); change(e.target.value) }}/>
        <button type="button" className="sn-storage-btn sn-storage-btn-secondary sn-storage-pick-btn"
          disabled={!!busy || committing} onClick={() => void check(kind)}>
          {busy === kind ? "选择中…" : kind === "source" ? "选择来源" : "选择目标"}
        </button>
      </div>
    </div>
  }

  return <div className="sn-storage-form">
    <p className="sn-storage-hint">{copying
      ? "从另一套工作区复制课程、原件和模型配置。原库保留，副本独立使用，之后的修改不会同步。"
      : "直接使用所选目录，后续编辑会写入原库。当前工作区保留，两边数据不会合并。"}
      请先退出使用来源的应用，只选择可信的本机目录。</p>
    {field("source", "已有工作区目录", source, setSource)}
    {copying && field("target", "副本保存位置", target, setTarget)}
    {!preview && <div className="sn-storage-actions">
      <button type="button" className="sn-storage-btn sn-storage-btn-primary"
        disabled={!data.source || (copying && !data.target) || !!busy || committing} onClick={() => void check("preview")}>
        {busy === "preview" ? "正在校验数据库和原件…" : "检查工作区"}
      </button>
      {busy && <button type="button" className="sn-storage-btn sn-storage-btn-secondary" onClick={reset}>取消</button>}
    </div>}
    <div ref={result}>
      {preview && <div className="sn-storage-confirm" role="region" aria-label="确认工作区切换">
        <h3 className="sn-storage-confirm-title">{preview.courses} 门课程（含归档） · 数据库 v{preview.version}</h3>
        <div className="sn-storage-diff">
          <div><span>当前</span><code className="sn-storage-mono">{preview.current_path}</code></div>
          <div><span>来源</span><code className="sn-storage-mono">{preview.source}</code></div>
          <div><span>重启后</span><code className="sn-storage-mono">{preview.path}</code></div>
        </div>
        <ul className="sn-storage-effects">
          <li>{copying ? "保留原库，若需升级只更新副本。" : "直接打开原库，后续修改会写入该目录。"}切回时选「打开已有工作区」并填入上次目录。</li>
          <li>{preview.providers} 个模型连接，{preview.keys_readable} 个密钥本机可解密，未测试连通性。
            {preview.keys_locked > 0 && <strong>有 {preview.keys_locked} 个密钥无法解密，需在「模型与厂商」重新填写。</strong>}</li>
          <li>不复制主密钥或登录会话。订阅和本机智能体沿用当前环境，未登录时需重新授权。</li>
        </ul>
        <div className="sn-storage-actions">
          <button type="button" className="sn-storage-btn sn-storage-btn-primary" disabled={committing} onClick={() => void confirm()}>
            {committing ? "正在处理，请勿退出…" : copying ? "确认复制，重启后启用" : "确认重启后打开"}
          </button>
          <button type="button" className="sn-storage-btn sn-storage-btn-secondary" disabled={committing} onClick={reset}>取消</button>
        </div>
      </div>}
      {error && <p className="sn-storage-alert sn-storage-alert-error" role="alert">{error}</p>}
    </div>
  </div>
}
