import { useEffect, useMemo, useRef, useState } from "react"
import { createPortal } from "react-dom"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import {
  AlertCircle,
  BookOpen,
  FileText,
  Layers,
  ListChecks,
  Sparkles,
  X,
} from "lucide-react"
import { Button } from "../../components/ui"
import type { SourceItem } from "../sources/types"
import {
  createForgeBatch,
  fetchForgeBatchScopeSuggestions,
  notifyForgeBatchesChanged,
  type ForgeBatchJob,
  type ForgeBatchKind,
  type ForgeBatchScopeSuggestions,
  type ForgeBatchSplitMode,
} from "./forgeApi"

export const MAX_FORGE_BATCH_ITEMS = 20
export const MAX_FORGE_BATCH_SCOPE_LEN = 120

const TOOL_LABELS: Record<ForgeBatchKind, string> = {
  quiz: "随堂测验",
  flashcards: "记忆闪卡",
  report: "精讲报告",
  exam_paper: "模拟试卷",
}

function stripExtension(filename: string): string {
  const trimmed = (filename || "").trim()
  if (!trimmed) return "未命名资料"
  const idx = trimmed.lastIndexOf(".")
  if (idx > 0 && idx >= trimmed.length - 6) {
    return trimmed.slice(0, idx)
  }
  return trimmed
}

export function parseBatchScopesText(raw: string): string[] {
  const lines = raw.split(/\r?\n/)
  const out: string[] = []
  const seen = new Set<string>()
  for (const line of lines) {
    const cleaned = line.replace(/\s+/g, " ").trim()
    if (!cleaned || seen.has(cleaned)) continue
    seen.add(cleaned)
    out.push(cleaned)
  }
  return out
}

export interface ForgeBatchModalProps {
  open: boolean
  onClose: () => void
  notebookId: string
  notebookTitle: string
  kind: ForgeBatchKind
  sources: readonly SourceItem[]
  initialSourceIds: readonly string[]
  sharedConfig: Record<string, unknown>
  initialPrompt?: string
  modelLabel: string
  modelAvailable: boolean
  summaryTags?: readonly string[]
  onCreated?: (batch: ForgeBatchJob) => void
}

export function ForgeBatchModal({
  open,
  onClose,
  notebookId,
  notebookTitle,
  kind,
  sources,
  initialSourceIds,
  sharedConfig,
  initialPrompt = "",
  modelLabel,
  modelAvailable,
  summaryTags = [],
  onCreated,
}: ForgeBatchModalProps) {
  const readySources = useMemo(
    () => sources.filter((s) => s.index_status === "ready"),
    [sources],
  )
  const [splitMode, setSplitMode] = useState<ForgeBatchSplitMode>("per_source")
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [scopesText, setScopesText] = useState("")
  const [titleTemplate, setTitleTemplate] = useState("")
  const [promptTemplate, setPromptTemplate] = useState("")
  const [suggestions, setSuggestions] = useState<ForgeBatchScopeSuggestions | null>(null)
  const [loadingSuggestions, setLoadingSuggestions] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [importHint, setImportHint] = useState<string | null>(null)
  const promptRef = useRef<HTMLTextAreaElement>(null)
  const wasOpenRef = useRef(false)

  const toolLabel = TOOL_LABELS[kind]

  // Initialize state cleanly each time modal transitions from closed -> open
  useEffect(() => {
    if (!open) {
      wasOpenRef.current = false
      return
    }
    if (wasOpenRef.current) return
    wasOpenRef.current = true
    setSelectedIds([...initialSourceIds])
    setSplitMode(readySources.length >= 2 ? "per_source" : "per_scope")
    setTitleTemplate("")
    setPromptTemplate(initialPrompt.trim())
    setScopesText("")
    setError(null)
    setImportHint(null)
    setSubmitting(false)
  }, [open, readySources, initialSourceIds, initialPrompt])

  // Load scope suggestions when modal is open
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    setSuggestions(null)
    setLoadingSuggestions(true)
    void fetchForgeBatchScopeSuggestions(notebookId, selectedIds, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setSuggestions(res)
      })
      .catch(() => {
        if (!controller.signal.aborted) setSuggestions(null)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingSuggestions(false)
      })
    return () => controller.abort()
  }, [open, notebookId, selectedIds])

  // Close on Escape
  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting) {
        event.preventDefault()
        onClose()
      }
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [open, submitting, onClose])

  const parsedScopes = useMemo(() => parseBatchScopesText(scopesText), [scopesText])
  const selectedSourceItems = useMemo(() => {
    const map = new Map(readySources.map((s) => [s.id, s]))
    return selectedIds.map((id) => map.get(id)).filter((s): s is SourceItem => Boolean(s))
  }, [readySources, selectedIds])

  const itemLabels = useMemo(() => {
    if (splitMode === "per_source") {
      return selectedSourceItems.map((s) => stripExtension(s.filename))
    }
    return parsedScopes
  }, [splitMode, selectedSourceItems, parsedScopes])

  const itemCount = itemLabels.length
  const overLimit = itemCount > MAX_FORGE_BATCH_ITEMS
  const overLengthScope = useMemo(
    () => (splitMode === "per_scope" ? parsedScopes.find((s) => s.length > MAX_FORGE_BATCH_SCOPE_LEN) ?? null : null),
    [splitMode, parsedScopes],
  )
  const allowFreeGen = sharedConfig.allow_free_generation === true
  const unavailableCount = selectedIds.length - selectedSourceItems.length
  const missingSharedSources =
    splitMode === "per_scope" && !allowFreeGen && selectedIds.length === 0

  const validationIssue = useMemo(() => {
    if (!modelAvailable) return "当前未就绪可用 AI 模型，请先配置或选择模型。"
    if (unavailableCount) return "所选资料未全部就绪，请等待索引或重新选择。"
    if (splitMode === "per_source" && itemCount === 0) return "请至少勾选 1 份已索引资料。"
    if (splitMode === "per_scope" && itemCount === 0) return "请至少输入 1 条章节/知识点范围（每行一条）。"
    if (overLimit) return `单批最多支持 ${MAX_FORGE_BATCH_ITEMS} 项，当前共 ${itemCount} 项，请精简后再提交。`
    if (overLengthScope) return `单条范围不能超过 ${MAX_FORGE_BATCH_SCOPE_LEN} 字：「${overLengthScope.slice(0, 20)}…」`
    if (missingSharedSources) return "请至少勾选 1 份共用参考资料，或在工具内开启自由生成模式。"
    return null
  }, [modelAvailable, splitMode, itemCount, overLimit, overLengthScope, missingSharedSources, unavailableCount])

  const previewItems = useMemo(() => {
    const tpl = titleTemplate.trim()
    return itemLabels.slice(0, 6).map((label) => {
      if (tpl) {
        return tpl.replace(/\{\{来源名\}\}/g, label).replace(/\{\{范围\}\}/g, label)
      }
      return splitMode === "per_source"
        ? `${label} · ${toolLabel}`
        : `${notebookTitle} · ${label} · ${toolLabel}`
    })
  }, [itemLabels, titleTemplate, splitMode, toolLabel, notebookTitle])

  const firstScopePromptPreview = useMemo(() => {
    if (splitMode !== "per_scope") return ""
    const sampleScope = parsedScopes[0] || "第1-3章 关系数据库与SQL基础"
    const tpl = promptTemplate.trim()
    if (tpl.includes("{{范围}}")) {
      return tpl.replace(/\{\{范围\}\}/g, sampleScope).replace(/\{\{来源名\}\}/g, sampleScope)
    }
    const prefix = `【范围限制：仅覆盖 ${sampleScope}】`
    return tpl ? `${prefix} ${tpl}` : prefix
  }, [splitMode, parsedScopes, promptTemplate])

  const bookScopes = useMemo(() => {
    const first = suggestions?.book_chapters?.[0]
    return first ? { label: first.label, scopes: first.scopes } : null
  }, [suggestions])

  const outlineScopes = useMemo(() => {
    const groups = suggestions?.source_outlines ?? []
    if (groups.length === 0) return null
    const merged: string[] = []
    const seen = new Set<string>()
    for (const g of groups) {
      for (const s of g.scopes) {
        if (!seen.has(s)) {
          seen.add(s)
          merged.push(s)
        }
        if (merged.length >= MAX_FORGE_BATCH_ITEMS) break
      }
      if (merged.length >= MAX_FORGE_BATCH_ITEMS) break
    }
    return merged.length > 0 ? { count: groups.length, scopes: merged } : null
  }, [suggestions])

  if (!open) return null

  const toggleSource = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    )
  }

  const handleImportScopes = (scopes: string[], sourceDesc: string) => {
    const capped = scopes.slice(0, MAX_FORGE_BATCH_ITEMS)
    setScopesText(capped.join("\n"))
    setImportHint(`已导入 ${capped.length} 条范围（来自${sourceDesc}）`)
    setError(null)
  }

  const insertPlaceholder = (token: "{{范围}}" | "{{来源名}}") => {
    const el = promptRef.current
    if (!el) {
      setPromptTemplate((prev) => (prev ? `${prev} ${token}` : token))
      return
    }
    const start = el.selectionStart ?? promptTemplate.length
    const end = el.selectionEnd ?? promptTemplate.length
    const next = promptTemplate.slice(0, start) + token + promptTemplate.slice(end)
    setPromptTemplate(next)
    window.requestAnimationFrame(() => {
      el.focus()
      const pos = start + token.length
      el.setSelectionRange(pos, pos)
    })
  }

  const handleSubmit = async () => {
    if (submitting || validationIssue) return
    setSubmitting(true)
    setError(null)
    try {
      const created = await createForgeBatch(notebookId, {
        kind,
        split_mode: splitMode,
        title_template: titleTemplate.trim(),
        source_ids: selectedIds,
        scopes: splitMode === "per_scope" ? parsedScopes : [],
        prompt_template: promptTemplate.trim(),
        shared_config: sharedConfig,
      })
      notifyForgeBatchesChanged(notebookId)
      onCreated?.(created)
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交批量生成任务失败，请重试。")
    } finally {
      setSubmitting(false)
    }
  }

  const modalContent = (
    <div
      className="sn-forge-batch-backdrop"
      data-testid="forge-batch-modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting) {
          onClose()
        }
      }}
    >
      <div
        className="sn-forge-batch-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="sn-forge-batch-modal-title"
        data-testid="forge-batch-modal"
      >
        <div className="sn-forge-batch-modal-head">
          <div className="sn-forge-batch-modal-title-group">
            <span className="sn-forge-batch-modal-icon" aria-hidden="true">
              <Layers size={16} />
            </span>
            <div>
              <h2 id="sn-forge-batch-modal-title">批量生成 · {toolLabel}</h2>
              <p className="sn-forge-batch-modal-sub">
                复用当前工具配置，后端持久化串行队列逐项生成，上限 {MAX_FORGE_BATCH_ITEMS} 项
              </p>
            </div>
          </div>
          <button
            type="button"
            className="sn-icon-btn"
            aria-label="关闭批量生成窗口"
            disabled={submitting}
            onClick={onClose}
          >
            <X size={16} />
          </button>
        </div>

        <div className="sn-forge-batch-modal-body">
          {summaryTags.length > 0 && (
            <div className="sn-forge-batch-inherited-strip" aria-label="已带入当前配置">
              <span className="sn-forge-batch-inherited-label">已带入配置</span>
              <div className="sn-forge-batch-inherited-tags">
                {summaryTags.map((tag, idx) => (
                  <span key={`${tag}-${idx}`} className="sn-forge-batch-tag">
                    {tag}
                  </span>
                ))}
                {kind === "exam_paper" && (
                  <span className="sn-forge-batch-tag is-accent">每项固定 1 套</span>
                )}
              </div>
            </div>
          )}

          {/* Split mode switcher */}
          <div className="sn-forge-batch-mode-row">
            <div
              className="sn-forge-seg sn-forge-batch-seg"
              role="tablist"
              aria-label="批量拆分模式"
              data-testid="forge-batch-split-mode"
            >
              <button
                type="button"
                role="tab"
                aria-selected={splitMode === "per_source"}
                className={splitMode === "per_source" ? "is-active" : ""}
                data-testid="forge-batch-mode-per-source"
                onClick={() => {
                  setSplitMode("per_source")
                  setError(null)
                }}
              >
                <FileText size={13} />
                <span>按资料逐份生成</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={splitMode === "per_scope"}
                className={splitMode === "per_scope" ? "is-active" : ""}
                data-testid="forge-batch-mode-per-scope"
                onClick={() => {
                  setSplitMode("per_scope")
                  setError(null)
                }}
              >
                <ListChecks size={13} />
                <span>按范围清单生成</span>
              </button>
            </div>
          </div>

          {unavailableCount > 0 && (
            <div className="sn-forge-batch-alert" role="alert">
              所选资料可用 {selectedSourceItems.length}/{selectedIds.length} 份。
              <button type="button" className="sn-forge-link-btn"
                onClick={() => setSelectedIds(selectedSourceItems.map((item) => item.id))}>
                移除未就绪项
              </button>
            </div>
          )}
          {splitMode === "per_source" ? (
            <div className="sn-forge-batch-section" data-testid="forge-batch-per-source-panel">
              <div className="sn-forge-batch-section-head">
                <span className="sn-forge-batch-section-title">
                  选择要逐份生成的资料（已选 {selectedSourceItems.length} / {readySources.length}，上限 {MAX_FORGE_BATCH_ITEMS}）
                </span>
                <div className="sn-forge-sources-ops">
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onClick={() =>
                      setSelectedIds(
                        readySources.slice(0, MAX_FORGE_BATCH_ITEMS).map((s) => s.id),
                      )
                    }
                  >
                    全选前 {Math.min(readySources.length, MAX_FORGE_BATCH_ITEMS)} 份
                  </button>
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onClick={() => setSelectedIds([])}
                  >
                    清空
                  </button>
                </div>
              </div>

              {readySources.length === 0 ? (
                <p className="sn-forge-batch-empty">
                  当前课程暂无已建立索引的资料，请先在左侧资料栏完成索引。
                </p>
              ) : (
                <div className="sn-forge-batch-source-list" role="group" aria-label="资料勾选列表">
                  {readySources.map((src) => {
                    const checked = selectedIds.includes(src.id)
                    return (
                      <label
                        key={src.id}
                        className={`sn-forge-batch-source-item${checked ? " is-checked" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleSource(src.id)}
                        />
                        <span className="sn-forge-batch-source-name" title={src.filename}>
                          {src.filename}
                        </span>
                      </label>
                    )
                  })}
                </div>
              )}

              <div className="sn-forge-batch-field">
                <div className="sn-forge-batch-section-head">
                  <label htmlFor="sn-batch-title-tpl-source">标题模板（可选）</label>
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onClick={() => setTitleTemplate(`{{来源名}} · ${toolLabel}`)}
                  >
                    填入示例模板
                  </button>
                </div>
                <AutoGrowTextarea
                  id="sn-batch-title-tpl-source"
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={3}
                  allowNewlines={false}
                  data-testid="forge-batch-title-template"
                  placeholder={`默认：{{来源名}} · ${toolLabel}`}
                  value={titleTemplate}
                  maxLength={120}
                  onChange={(e) => setTitleTemplate(e.target.value)}
                />
              </div>

              <div className="sn-forge-batch-field">
                <div className="sn-forge-batch-section-head">
                  <label htmlFor="sn-batch-prompt-source">共享补充提示词（可选）</label>
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onClick={() => insertPlaceholder("{{来源名}}")}
                  >
                    + 插入 {"{{来源名}}"}
                  </button>
                </div>
                <textarea
                  id="sn-batch-prompt-source"
                  ref={promptRef}
                  rows={2}
                  className="sn-forge-textarea"
                  data-testid="forge-batch-prompt-template"
                  placeholder="可选：为每份资料统一追加要求，可用 {{来源名}} 引用当前文件名"
                  value={promptTemplate}
                  maxLength={4000}
                  onChange={(e) => setPromptTemplate(e.target.value)}
                />
              </div>
            </div>
          ) : (
            <div className="sn-forge-batch-section" data-testid="forge-batch-per-scope-panel">
              <div className="sn-forge-batch-section-head">
                <label htmlFor="sn-batch-scopes-textarea" className="sn-forge-batch-section-title">
                  范围清单（每行一条，共 {parsedScopes.length} / {MAX_FORGE_BATCH_ITEMS} 项）
                </label>
                <div className="sn-forge-batch-import-ops">
                  {bookScopes && (
                    <button
                      type="button"
                      className="sn-forge-batch-import-btn"
                      data-testid="forge-batch-import-book-chapters"
                      disabled={loadingSuggestions}
                      onClick={() => handleImportScopes(bookScopes.scopes, `教材《${bookScopes.label}》`)}
                    >
                      <BookOpen size={12} />
                      <span>导入教材章节 ({bookScopes.scopes.length})</span>
                    </button>
                  )}
                  {outlineScopes && (
                    <button
                      type="button"
                      className="sn-forge-batch-import-btn"
                      data-testid="forge-batch-import-source-outlines"
                      disabled={loadingSuggestions}
                      onClick={() => handleImportScopes(outlineScopes.scopes, "已选资料目录")}
                    >
                      <FileText size={12} />
                      <span>导入资料目录 ({outlineScopes.scopes.length})</span>
                    </button>
                  )}
                </div>
              </div>

              {importHint && (
                <p className="sn-forge-batch-import-hint" role="status">
                  {importHint}
                </p>
              )}

              <textarea
                id="sn-batch-scopes-textarea"
                rows={5}
                className="sn-forge-textarea sn-forge-batch-scopes-input"
                data-testid="forge-batch-scopes-input"
                placeholder={"每行输入一个范围，例如：\n第1-3章 关系数据库与SQL基础\n第4-5章 关系规范化与设计\n第6-8章 事务管理与并发控制"}
                value={scopesText}
                onChange={(e) => {
                  setScopesText(e.target.value)
                  setImportHint(null)
                }}
              />

              <details className="sn-forge-batch-shared-sources">
                <summary>
                  共用参考资料：已选 {selectedIds.length} 份
                  {allowFreeGen ? "（已开启自由生成）" : ""}
                </summary>
                {readySources.length === 0 ? (
                  <p className="sn-forge-batch-empty">当前课程暂无已索引资料。</p>
                ) : (
                  <div className="sn-forge-batch-source-list is-compact">
                    {readySources.map((src) => {
                      const checked = selectedIds.includes(src.id)
                      return (
                        <label
                          key={src.id}
                          className={`sn-forge-batch-source-item${checked ? " is-checked" : ""}`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleSource(src.id)}
                          />
                          <span className="sn-forge-batch-source-name" title={src.filename}>
                            {src.filename}
                          </span>
                        </label>
                      )
                    })}
                  </div>
                )}
              </details>

              <div className="sn-forge-batch-field">
                <div className="sn-forge-batch-section-head">
                  <label htmlFor="sn-batch-title-tpl-scope">标题模板（可选）</label>
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    onClick={() => setTitleTemplate(`${notebookTitle} · {{范围}} · ${toolLabel}`)}
                  >
                    填入示例模板
                  </button>
                </div>
                <AutoGrowTextarea
                  id="sn-batch-title-tpl-scope"
                  className="sn-forge-input"
                  minRows={1}
                  maxRows={3}
                  allowNewlines={false}
                  data-testid="forge-batch-title-template"
                  placeholder={`默认：${notebookTitle} · {{范围}} · ${toolLabel}`}
                  value={titleTemplate}
                  maxLength={120}
                  onChange={(e) => setTitleTemplate(e.target.value)}
                />
              </div>

              <div className="sn-forge-batch-field">
                <div className="sn-forge-batch-section-head">
                  <label htmlFor="sn-batch-prompt-scope">共享提示词模板（支持 {"{{范围}}"} 占位）</label>
                  <button
                    type="button"
                    className="sn-forge-link-btn"
                    data-testid="forge-batch-insert-scope-var"
                    onClick={() => insertPlaceholder("{{范围}}")}
                  >
                    + 插入 {"{{范围}}"}
                  </button>
                </div>
                <textarea
                  id="sn-batch-prompt-scope"
                  ref={promptRef}
                  rows={2}
                  className="sn-forge-textarea"
                  data-testid="forge-batch-prompt-template"
                  placeholder="例如：重点围绕【{{范围}}】命题与辨析，避免超纲；未写 {{范围}} 时将自动前置范围限定"
                  value={promptTemplate}
                  maxLength={4000}
                  onChange={(e) => setPromptTemplate(e.target.value)}
                />
                {firstScopePromptPreview && (
                  <p className="sn-forge-batch-prompt-preview" data-testid="forge-batch-prompt-preview">
                    首项提示词预览：{firstScopePromptPreview}
                  </p>
                )}
              </div>
            </div>
          )}

          {/* Live queue preview */}
          {itemCount > 0 && (
            <div className="sn-forge-batch-preview" data-testid="forge-batch-queue-preview">
              <div className="sn-forge-batch-preview-head">
                <span>队列预览（共 {itemCount} 项）</span>
                {overLimit && (
                  <span className="sn-forge-batch-limit-warn">超出上限 {MAX_FORGE_BATCH_ITEMS} 项</span>
                )}
              </div>
              <ol className="sn-forge-batch-preview-list">
                {previewItems.map((title, idx) => (
                  <li key={`${idx}-${title}`}>{title}</li>
                ))}
                {itemCount > previewItems.length && (
                  <li className="is-more">…其余 {itemCount - previewItems.length} 项将按顺序依次排队生成</li>
                )}
              </ol>
            </div>
          )}
        </div>

        <div className="sn-forge-batch-modal-foot">
          {(error || validationIssue) && (
            <div className="sn-forge-batch-alert" role="alert" data-testid="forge-batch-validation-error">
              <AlertCircle size={14} />
              <span>{error || validationIssue}</span>
            </div>
          )}
          <p className="sn-forge-batch-footer-summary" data-testid="forge-batch-footer-summary">
            共 {itemCount} 项 · 使用 {modelLabel || "默认 AI 模型"} · 后台串行逐项生成（刷新或切课不丢进度）
          </p>
          <div className="sn-forge-batch-footer-actions">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={submitting}
              onClick={onClose}
            >
              取消
            </Button>
            <Button
              type="button"
              variant="default"
              size="sm"
              disabled={submitting || Boolean(validationIssue)}
              onClick={() => void handleSubmit()}
              data-testid="forge-batch-submit-btn"
            >
              <Sparkles size={14} />
              <span>{submitting ? "正在提交批量队列…" : `开始批量生成（${itemCount} 项）`}</span>
            </Button>
          </div>
        </div>
      </div>
    </div>
  )

  const portalTarget =
    typeof document !== "undefined"
      ? (document.querySelector(".sn-workspace") ?? document.body)
      : null
  return portalTarget ? createPortal(modalContent, portalTarget) : modalContent
}
