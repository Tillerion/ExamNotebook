import { WorkspaceLink } from "../../cloud/Media"
import { useEffect, useId, useState } from "react"
import { Check, Copy, Download, RefreshCw } from "lucide-react"
import { IconClose, SourceKindIcon } from "../icons"
import {
  formatFileSize,
  getIndexStatusLabel,
  getKindLabel,
  isIndexableSource,
  normalizeIndexStatus,
} from "./formatters"
import {
  describeError,
  fetchSourceProperties,
  sourceFileUrl,
} from "./sourcesApi"
import type { SourceItem, SourcePropertiesResponse } from "./types"

type PropertiesTab = "general" | "details"

const EXTENSION_DESCRIPTIONS: Record<string, string> = {
  ".md": "Markdown 文档",
  ".markdown": "Markdown 文档",
  ".txt": "纯文本文档",
  ".pdf": "PDF 文档",
  ".docx": "Word 文档",
  ".doc": "Word 文档（旧版）",
  ".odt": "OpenDocument 文档",
  ".rtf": "富文本文档",
  ".pptx": "PowerPoint 演示文稿",
  ".ppt": "PowerPoint 演示文稿（旧版）",
  ".pps": "PowerPoint 放映文件",
  ".ppsx": "PowerPoint 放映文件",
  ".odp": "OpenDocument 演示文稿",
  ".xlsx": "Excel 工作簿",
  ".xls": "Excel 工作簿（旧版）",
  ".ods": "OpenDocument 表格",
  ".csv": "CSV 逗号分隔表格",
  ".tsv": "TSV 制表符分隔表格",
  ".png": "PNG 图像",
  ".jpg": "JPEG 图像",
  ".jpeg": "JPEG 图像",
  ".webp": "WebP 图像",
}

export function formatSourceTypeLabel(
  kind: SourceItem["kind"],
  extension: string,
): string {
  const ext = (extension || "").toLowerCase()
  const base = EXTENSION_DESCRIPTIONS[ext] ?? `${getKindLabel(kind)}文件`
  return ext ? `${base} (${ext})` : base
}

export function formatFullDateTime(iso: string | null | undefined): string {
  if (!iso) return "—"
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const y = date.getFullYear()
  const m = date.getMonth() + 1
  const d = date.getDate()
  const hh = String(date.getHours()).padStart(2, "0")
  const mm = String(date.getMinutes()).padStart(2, "0")
  const ss = String(date.getSeconds()).padStart(2, "0")
  return `${y}年${m}月${d}日 ${hh}:${mm}:${ss}`
}

export function formatParserDisplayName(
  props: Pick<
    SourcePropertiesResponse,
    | "kind"
    | "index_status"
    | "index_parser"
    | "index_image_method"
    | "index_pdf_progress"
  >,
): string {
  const parser = (props.index_parser ?? "").trim().toLowerCase()
  const imageMethod = (props.index_image_method ?? "").trim().toLowerCase()
  const status = props.index_status

  if (status === "unsupported") return "当前格式不支持索引"
  if (!parser) {
    if (status === "indexing") return "正在解析与索引中…"
    if (status === "not_indexed") return "尚未索引"
    if (status === "ready") return "内置解析器"
    return "—"
  }

  if (parser === "mineru") {
    if (props.index_pdf_progress && props.index_pdf_progress.total_pages > 0) {
      return `MinerU 云端解析（分段 ${props.index_pdf_progress.processed_pages}/${props.index_pdf_progress.total_pages} 页）`
    }
    return "MinerU 云端解析"
  }
  if (parser === "markitdown") return "MarkItDown 文档解析"
  if (parser === "docling") return "Docling 结构化解析"
  if (parser === "vision_llm") return "视觉大模型识图（Vision LLM）"
  if (parser === "builtin") {
    if (imageMethod === "vision_llm" || imageMethod === "vision_slot") return "视觉大模型识图（Vision LLM）"
    if (imageMethod === "windows_ocr" || imageMethod === "local_ocr" || imageMethod === "ocr") {
      return "Windows 本机 OCR"
    }
    if (imageMethod === "tesseract") return "Tesseract 本机 OCR"
    if (imageMethod === "image_meta") return "图片元数据（未提取文字）"
    if (props.kind === "pdf") return "内置 PDF 解析器"
    if (props.kind === "markdown" || props.kind === "text") {
      return "内置解析器（纯文本 / Markdown 切块）"
    }
    if (props.kind === "spreadsheet") return "内置解析器（表格逐行提取）"
    if (props.kind === "image") return "内置解析器（图像文本提取）"
    return "内置解析器（OOXML 本地结构提取）"
  }
  return parser
}

export function formatRetrievalStrategyLabel(
  props: Pick<
    SourcePropertiesResponse,
    "index_status" | "chunk_count" | "total_chars" | "direct_read_eligible" | "direct_read_max_chars" | "embedding_count" | "outline_node_count"
  >,
): string {
  if (props.index_status !== "ready" || props.chunk_count <= 0) {
    return "暂未进入检索库"
  }
  const threshold = props.direct_read_max_chars.toLocaleString("zh-CN")
  if (props.direct_read_eligible) {
    return `全文直读（总字符 ≤ ${threshold}，提问可直接读完全文）`
  }
  const modes: string[] = []
  if (props.embedding_count > 0) {
    modes.push("BGE 向量 + 关键词混合检索")
  } else {
    modes.push("关键词检索")
  }
  if (props.outline_node_count > 0) {
    modes.push("支持 PageIndex 目录检索")
  }
  return `${modes.join(" · ")}（超过 ${threshold} 字符直读阈值）`
}

export interface SourcePropertiesDialogProps {
  notebookId: string
  source: SourceItem
  onClose: () => void
  onReindex?: (source: SourceItem) => void
  reindexing?: boolean
  reindexDialogOpen?: boolean
  reindexError?: string
}

export function SourcePropertiesDialog({
  notebookId,
  source,
  onClose,
  onReindex,
  reindexing = false,
  reindexDialogOpen = false,
  reindexError,
}: SourcePropertiesDialogProps) {
  const titleId = useId()
  const [activeTab, setActiveTab] = useState<PropertiesTab>("general")
  const [data, setData] = useState<SourcePropertiesResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [copiedKey, setCopiedKey] = useState<string | null>(null)

  useEffect(() => {
    if (reindexing) return
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    fetchSourceProperties(notebookId, source.id, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setData(res)
          setLoading(false)
        }
      })
      .catch((err) => {
        if (controller.signal.aborted) return
        setError(describeError(err, "加载资料属性失败。"))
        setLoading(false)
      })
    return () => controller.abort()
  }, [notebookId, source.id, source.version, source.index_status, reindexing])

  useEffect(() => {
    if (reindexDialogOpen) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault()
        onClose()
      }
    }
    window.addEventListener("keydown", handleKeyDown)
    return () => window.removeEventListener("keydown", handleKeyDown)
  }, [onClose, reindexDialogOpen])

  const handleCopy = (key: string, value: string) => {
    if (!value || typeof navigator === "undefined" || !navigator.clipboard) return
    void navigator.clipboard.writeText(value).then(() => {
      setCopiedKey(key)
      window.setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev))
      }, 1600)
    })
  }

  const effectiveStatus = normalizeIndexStatus(
    data?.index_status ?? source.index_status,
    source.kind,
    source.filename,
  )
  const canReindex = isIndexableSource(source) && Boolean(onReindex)
  const downloadHref = sourceFileUrl(notebookId, source.id, true)
  const ext = data?.extension ?? (source.filename.includes(".") ? `.${source.filename.split(".").pop()!.toLowerCase()}` : "")
  const locationLabel = data
    ? `${data.notebook_title} / ${data.folder_name ?? "根目录"}`
    : "加载中…"

  return (
    <div
      className="sn-sources-delete-backdrop sn-props-backdrop"
      data-testid="source-properties-backdrop"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose()
        }
      }}
    >
      <div
        className="sn-props-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="source-properties-dialog"
      >
        <div className="sn-props-head">
          <div className="sn-props-head-title-wrap">
            <SourceKindIcon kind={source.kind} size={16} />
            <h2 id={titleId} className="sn-props-title" title={source.filename}>
              {source.filename} 属性
            </h2>
          </div>
          <button
            type="button"
            className="sn-sources-delete-close"
            onClick={onClose}
            aria-label="关闭属性窗口"
          >
            <IconClose size={14} />
          </button>
        </div>

        <div className="sn-props-tabs" role="tablist" aria-label="属性分类">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "general"}
            className={`sn-props-tab${activeTab === "general" ? " is-active" : ""}`}
            data-testid="source-props-tab-general"
            onClick={() => setActiveTab("general")}
          >
            常规
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "details"}
            className={`sn-props-tab${activeTab === "details" ? " is-active" : ""}`}
            data-testid="source-props-tab-details"
            onClick={() => setActiveTab("details")}
          >
            索引详情
          </button>
        </div>

        <div className="sn-props-body">
          {error && (
            <div className="sn-props-alert is-error" role="alert">
              {error}
            </div>
          )}

          {activeTab === "general" ? (
            <div className="sn-props-general" data-testid="source-props-panel-general">
              <div className="sn-props-identity">
                <div className="sn-props-identity-icon">
                  <SourceKindIcon kind={source.kind} size={24} />
                </div>
                <div className="sn-props-identity-name-box">
                  <div className="sn-props-filename-readout" title={source.filename}>
                    {source.filename}
                  </div>
                  <div className="sn-props-identity-badges">
                    <span className="sn-props-pill">v{data?.version ?? source.version}</span>
                    {source.note_id && (
                      <span className="sn-props-pill is-accent">课程笔记同步副本</span>
                    )}
                    {data && !data.file_exists && (
                      <span className="sn-props-pill is-warn">原件文件缺失</span>
                    )}
                  </div>
                </div>
              </div>

              <div className="sn-props-divider" />

              <dl className="sn-props-grid">
                <dt>文件类型：</dt>
                <dd>{formatSourceTypeLabel(source.kind, ext)}</dd>

                <dt>所在位置：</dt>
                <dd>{locationLabel}</dd>

                <dt>文件大小：</dt>
                <dd>
                  {formatFileSize(data?.size ?? source.size)}（
                  {(data?.size ?? source.size).toLocaleString("zh-CN")} 字节）
                </dd>
              </dl>

              <div className="sn-props-divider" />

              <dl className="sn-props-grid">
                <dt>导入时间：</dt>
                <dd>{formatFullDateTime(data?.created_at ?? source.created_at)}</dd>

                <dt>修改时间：</dt>
                <dd>{loading && !data ? "读取中…" : formatFullDateTime(data?.modified_at)}</dd>

                <dt>副本路径：</dt>
                <dd className="sn-props-copy-row">
                  <code className="sn-props-code" title={data?.storage_relative_path ?? ""}>
                    {data?.storage_relative_path ?? "—"}
                  </code>
                  {data?.storage_relative_path && (
                    <button
                      type="button"
                      className="sn-props-copy-btn"
                      onClick={() => handleCopy("path", data.storage_relative_path)}
                      title="复制工作区相对路径"
                    >
                      {copiedKey === "path" ? <Check size={12} /> : <Copy size={12} />}
                    </button>
                  )}
                </dd>

                <dt>SHA-256：</dt>
                <dd className="sn-props-copy-row">
                  <code className="sn-props-code" title={data?.sha256 ?? source.sha256}>
                    {(data?.sha256 ?? source.sha256).slice(0, 16)}…
                  </code>
                  <button
                    type="button"
                    className="sn-props-copy-btn"
                    onClick={() => handleCopy("sha256", data?.sha256 ?? source.sha256)}
                    title="复制完整 SHA-256 校验值"
                  >
                    {copiedKey === "sha256" ? <Check size={12} /> : <Copy size={12} />}
                  </button>
                </dd>
              </dl>

              <div className="sn-props-divider" />

              <div className="sn-props-index-section" data-testid="source-props-index-summary">
                <div className="sn-props-section-label">索引与解析方式</div>
                <dl className="sn-props-grid">
                  <dt>索引状态：</dt>
                  <dd>
                    <span className={`sn-props-status-badge is-${effectiveStatus}`}>
                      {getIndexStatusLabel(effectiveStatus)}
                    </span>
                  </dd>

                  <dt>解析引擎：</dt>
                  <dd data-testid="source-props-parser-value">
                    {loading && !data
                      ? "读取中…"
                      : data
                        ? formatParserDisplayName(data)
                        : formatParserDisplayName({
                            kind: source.kind,
                            index_status: effectiveStatus,
                            index_parser: source.index_parser ?? null,
                            index_image_method: source.index_image_method ?? null,
                            index_pdf_progress: source.index_pdf_progress ?? null,
                          })}
                  </dd>

                  <dt>最近索引：</dt>
                  <dd>{loading && !data ? "读取中…" : formatFullDateTime(data?.indexed_at)}</dd>
                </dl>

                {data?.index_fallback && (
                  <div className="sn-props-alert is-warn" data-testid="source-props-fallback-note">
                    <strong>已触发自动回退：</strong>
                    {data.index_fallback_reason ||
                      "首选云端/外部解析器未完成，系统已自动回退至内置解析器以保证可检索。"}
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="sn-props-details" data-testid="source-props-panel-details">
              {loading && !data ? (
                <div className="sn-props-loading">正在统计切块、向量与目录树信息…</div>
              ) : (
                <table className="sn-props-table">
                  <thead>
                    <tr>
                      <th>属性</th>
                      <th>值</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr className="sn-props-table-group">
                      <td colSpan={2}>检索与知识库</td>
                    </tr>
                    <tr>
                      <td>对话读取策略</td>
                      <td data-testid="source-props-strategy-value">
                        {data ? formatRetrievalStrategyLabel(data) : "—"}
                      </td>
                    </tr>
                    <tr>
                      <td>索引切块数</td>
                      <td>{data ? `${data.chunk_count.toLocaleString("zh-CN")} 块` : "—"}</td>
                    </tr>
                    <tr>
                      <td>提取字符数</td>
                      <td>{data ? `${data.total_chars.toLocaleString("zh-CN")} 字符` : "—"}</td>
                    </tr>
                    <tr>
                      <td>内容覆盖范围</td>
                      <td>{data?.coverage_label ?? "—"}</td>
                    </tr>
                    <tr>
                      <td>向量检索（Embedding）</td>
                      <td>
                        {data && data.embedding_count > 0
                          ? `已向量化 ${data.embedding_count} / ${data.chunk_count} 块（${data.embedding_model ?? "本地向量"}${data.embedding_dim ? ` · ${data.embedding_dim} 维` : ""}）`
                          : "仅关键词索引（未生成向量）"}
                      </td>
                    </tr>
                    <tr>
                      <td>PageIndex 目录树</td>
                      <td>
                        {data && data.outline_node_count > 0
                          ? `已构建（${data.outline_node_count} 个章节节点）`
                          : "未构建"}
                      </td>
                    </tr>
                    <tr>
                      <td>多模态证据资产</td>
                      <td>
                        {data && data.evidence_asset_count > 0
                          ? `${data.evidence_asset_count} 项（图片 / 表格 / 图表）`
                          : "0 项"}
                      </td>
                    </tr>
                    {data?.index_pdf_progress && (
                      <tr>
                        <td>PDF 分段解析进度</td>
                        <td>
                          {data.index_pdf_progress.processed_pages} /{" "}
                          {data.index_pdf_progress.total_pages} 页
                        </td>
                      </tr>
                    )}

                    <tr className="sn-props-table-group">
                      <td colSpan={2}>底层文件元数据</td>
                    </tr>
                    <tr>
                      <td>MIME 类型</td>
                      <td>
                        <code className="sn-props-code">{data?.mime ?? source.mime}</code>
                      </td>
                    </tr>
                    <tr>
                      <td>原始解析器 ID</td>
                      <td>
                        <code className="sn-props-code">{data?.index_parser ?? "—"}</code>
                      </td>
                    </tr>
                    <tr>
                      <td>索引契约版本</td>
                      <td>{data?.index_version ? `v${data.index_version}` : "—"}</td>
                    </tr>
                    <tr>
                      <td>资料版本</td>
                      <td>v{data?.version ?? source.version}</td>
                    </tr>
                    <tr>
                      <td>Source ID</td>
                      <td>
                        <div className="sn-props-copy-row">
                          <code className="sn-props-code">{source.id}</code>
                          <button
                            type="button"
                            className="sn-props-copy-btn"
                            onClick={() => handleCopy("id", source.id)}
                            title="复制 Source ID"
                          >
                            {copiedKey === "id" ? <Check size={12} /> : <Copy size={12} />}
                          </button>
                        </div>
                      </td>
                    </tr>
                    <tr>
                      <td>完整 SHA-256</td>
                      <td>
                        <div className="sn-props-copy-row">
                          <code className="sn-props-code sn-props-code-wrap">
                            {data?.sha256 ?? source.sha256}
                          </code>
                          <button
                            type="button"
                            className="sn-props-copy-btn"
                            onClick={() => handleCopy("sha_full", data?.sha256 ?? source.sha256)}
                            title="复制完整 SHA-256"
                          >
                            {copiedKey === "sha_full" ? <Check size={12} /> : <Copy size={12} />}
                          </button>
                        </div>
                      </td>
                    </tr>
                  </tbody>
                </table>
              )}
            </div>
          )}
        </div>

        {reindexError && (
          <p className="sn-props-reindex-error" role="alert">{reindexError}</p>
        )}
        <div className="sn-props-foot">
          <div className="sn-props-foot-left">
            {canReindex && (
              <button
                type="button"
                className="sn-props-action-btn"
                disabled={reindexing || effectiveStatus === "indexing"}
                onClick={() => onReindex?.(source)}
                data-testid="source-props-reindex-btn"
              >
                <RefreshCw size={13} />
                <span>{reindexing || effectiveStatus === "indexing" ? "索引中…" : "重新索引"}</span>
              </button>
            )}
            <WorkspaceLink
              className="sn-props-action-btn"
              href={downloadHref}
              download={source.filename}
              data-testid="source-props-download-btn"
            >
              <Download size={13} />
              <span>下载原件</span>
            </WorkspaceLink>
          </div>
          <button
            type="button"
            className="sn-props-primary-btn"
            onClick={onClose}
            data-testid="source-props-close-btn"
          >
            确定
          </button>
        </div>
      </div>
    </div>
  )
}
