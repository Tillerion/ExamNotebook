import { useEffect, useId, useRef, useState } from "react"
import { isPersonalCloud, remote } from "../../cloud/client"
import { IconClose, SourceKindIcon } from "../icons"
import { fetchParserHubOverview, type ParserHubOverview } from "../settings/providerHubApi"
import { getIndexStatusLabel, normalizeIndexStatus } from "./formatters"
import { formatParserDisplayName } from "./SourcePropertiesDialog"
import type { SourceIndexOptions } from "./sourcesApi"
import type { SourceItem } from "./types"

interface EngineChoice {
  id: string
  label: string
  available: boolean
  detail: string
  options: SourceIndexOptions
}

interface ReindexParserDialogProps {
  source: SourceItem
  busy: boolean
  onClose: () => void
  onConfirm: (options: SourceIndexOptions) => void
}

export function ReindexParserDialog({
  source,
  busy,
  onClose,
  onConfirm,
}: ReindexParserDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const [selectedId, setSelectedId] = useState("auto")
  const [overview, setOverview] = useState<ParserHubOverview | null>(null)
  const [loadFailed, setLoadFailed] = useState(false)
  const image = source.kind === "image"

  useEffect(() => {
    const dialog = dialogRef.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  const strictRemote = remote && !isPersonalCloud()

  useEffect(() => {
    if (strictRemote) return
    const controller = new AbortController()
    fetchParserHubOverview({ includeImageMethods: image, signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) setOverview(value)
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoadFailed(true)
      })
    return () => controller.abort()
  }, [image, strictRemote])

  const choices: EngineChoice[] = [{
    id: "auto",
    label: "自动（沿用工作区设置）",
    available: true,
    detail: "按为此文件类型配置的解析方式处理。",
    options: image ? { imageMethod: "auto" } : {},
  }]
  for (const parser of overview?.parsers ?? []) {
    if (!parser.supported_kinds.includes(source.kind) || (image && parser.id === "builtin")) continue
    const missingMineruToken = parser.id === "mineru" && parser.mode === "cloud_api" && !parser.available
    choices.push({
      id: parser.id,
      label: parser.id === "mineru" ? "MinerU" : parser.display_name,
      available: parser.available,
      detail: missingMineruToken ? "请在设置中配置 MinerU API Token。" : parser.status_message,
      options: { parserId: parser.id },
    })
  }
  for (const method of overview?.image_methods ?? []) {
    choices.push({
      id: method.id,
      label: method.display_name,
      available: method.available,
      detail: method.status_message,
      options: { imageMethod: method.id },
    })
  }

  const selected = choices.find((choice) => choice.id === selectedId)
  const status = normalizeIndexStatus(source.index_status, source.kind, source.filename)
  const lastEngine = source.index_parser || source.index_image_method
    ? formatParserDisplayName({
        ...source,
        index_parser: source.index_parser ?? "builtin",
        index_image_method: source.index_image_method ?? null,
        index_pdf_progress: source.index_pdf_progress ?? null,
      })
    : "无记录"
  const canSubmit = Boolean(selected?.available) && !busy && status !== "indexing"

  return (
    <dialog
      className="sn-props-dialog sn-reindex-dialog"
      ref={dialogRef}
      aria-labelledby={titleId}
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <form onSubmit={(event) => {
        event.preventDefault()
        if (canSubmit && selected) onConfirm(selected.options)
      }}>
        <div className="sn-props-head">
          <div className="sn-props-head-title-wrap">
            <SourceKindIcon kind={source.kind} size={16} />
            <h2 id={titleId} className="sn-props-title">重新索引</h2>
          </div>
          <button
            type="button"
            className="sn-sources-delete-close"
            onClick={onClose}
            aria-label="关闭重新索引窗口"
          >
            <IconClose size={14} />
          </button>
        </div>
        <div className="sn-reindex-body">
          <p className="sn-reindex-filename">{source.filename}</p>
          <dl className="sn-reindex-summary">
            <div><dt>当前状态</dt><dd>{getIndexStatusLabel(status)}</dd></div>
            <div><dt>上次使用</dt><dd>{lastEngine}</dd></div>
          </dl>
          <fieldset className="sn-reindex-options">
            <legend>选择本次解析方式</legend>
            {choices.map((choice) => {
              const detailId = `${titleId}-${choice.id}`
              return (
                <label className="sn-reindex-option" key={choice.id}>
                  <span>
                    <span className="sn-reindex-option-title">
                      {choice.label}
                      {choice.id !== "auto" && (
                        <small>{choice.available ? "可用" : "不可用"}</small>
                      )}
                    </span>
                    <span className="sn-reindex-detail" id={detailId}>{choice.detail}</span>
                  </span>
                  <input
                    type="radio"
                    name={titleId}
                    aria-label={choice.label}
                    aria-describedby={detailId}
                    checked={selectedId === choice.id}
                    disabled={!choice.available}
                    onChange={() => setSelectedId(choice.id)}
                  />
                </label>
              )
            })}
          </fieldset>
          {!overview && !strictRemote && (
            <p className="sn-reindex-detail" role="status">
              {loadFailed ? "无法读取可选引擎，仍可使用自动方式。" : "正在读取可用的解析引擎…"}
            </p>
          )}
        </div>
        <div className="sn-props-foot sn-reindex-foot">
          <button type="button" className="sn-props-action-btn" onClick={onClose}>取消</button>
          <button type="submit" className="sn-props-primary-btn" disabled={!canSubmit}>开始索引</button>
        </div>
      </form>
    </dialog>
  )
}
