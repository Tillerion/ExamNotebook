import { useEffect, useMemo, useRef, useState } from "react"
import { exportConversationMarkdown, formatErrorMessage } from "../api"
import {
  distillTurnForTarget,
  loadSavedExportPrefs,
  saveExportPrefs,
  type ConversationExportTurn,
  type ExportFlavor,
} from "./conversationExport"

export interface ExportConversationDialogProps {
  notebookId: string
  conversationId: string
  conversationTitle: string
  allTurns: readonly ConversationExportTurn[]
  initialSelectedIds?: readonly string[]
  onClose: () => void
  onExported?: (info: { filename: string; kind: "markdown" | "zip"; turns: number; attachmentCount: number }) => void
}

export function ExportConversationDialog({
  notebookId,
  conversationId,
  conversationTitle,
  allTurns,
  initialSelectedIds,
  onClose,
  onExported,
}: ExportConversationDialogProps) {
  const savedPrefs = useMemo(() => loadSavedExportPrefs(), [])
  const [selectedIds, setSelectedIds] = useState<Set<string>>(() => {
    if (initialSelectedIds && initialSelectedIds.length > 0) {
      return new Set(initialSelectedIds)
    }
    return new Set(allTurns.map((t) => t.assistantMessageId))
  })
  const [title, setTitle] = useState(conversationTitle || "课程对话导出")
  const [flavor, setFlavor] = useState<ExportFlavor>(savedPrefs.flavor)
  const [attachmentFolder, setAttachmentFolder] = useState(savedPrefs.attachmentFolder)
  const [includeQuestion, setIncludeQuestion] = useState(true)
  const [includeImages, setIncludeImages] = useState(true)
  const [includeWidgetHtml, setIncludeWidgetHtml] = useState(savedPrefs.includeWidgetHtml)
  const [includeToc, setIncludeToc] = useState(true)
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [doneMessage, setDoneMessage] = useState<string | null>(null)
  const dialogRef = useRef<HTMLDivElement>(null)

  const selectedTurns = useMemo(
    () => allTurns.filter((t) => selectedIds.has(t.assistantMessageId)),
    [allTurns, selectedIds],
  )

  const stats = useMemo(() => {
    let imageCount = 0
    let widgetTurnCount = 0
    let visualTurnCount = 0
    for (const t of selectedTurns) {
      imageCount += t.attachments.filter((a) => a.kind === "image").length
      if (t.hasWidgets) widgetTurnCount += 1
      if (t.hasVisuals) visualTurnCount += 1
    }
    return { imageCount, widgetTurnCount, visualTurnCount }
  }, [selectedTurns])

  const likelyZip =
    (includeImages && (stats.imageCount > 0 || stats.visualTurnCount > 0)) ||
    (includeWidgetHtml && stats.widgetTurnCount > 0)

  useEffect(() => {
    saveExportPrefs({ attachmentFolder, flavor, includeWidgetHtml })
  }, [attachmentFolder, flavor, includeWidgetHtml])

  useEffect(() => {
    dialogRef.current?.querySelector<HTMLInputElement>("input[type='text']")?.focus()
  }, [])

  function toggleTurn(id: string) {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  async function handleExport() {
    if (exporting || selectedTurns.length === 0) return
    setExporting(true)
    setError(null)
    setDoneMessage(null)
    try {
      const turnPayloads = []
      for (const turn of selectedTurns) {
        const distilled = await distillTurnForTarget(turn, {
          target: flavor,
          includeImages,
          includeWidgetHtml,
        })
        turnPayloads.push({
          user_question: turn.userQuestion || undefined,
          answer_markdown: distilled.answerMarkdown,
          attachment_ids: turn.attachments.map((a) => a.id),
          citations: turn.citations.map((c) => ({
            source_id: c.source_id,
            filename: c.filename,
            locator: c.locator as unknown as Record<string, unknown>,
          })),
          captured_assets: distilled.capturedAssets,
        })
      }

      const result = await exportConversationMarkdown(notebookId, conversationId, {
        flavor,
        attachment_folder: attachmentFolder.trim() || "附件",
        include_question: includeQuestion,
        include_images: includeImages,
        include_toc: includeToc,
        include_widget_html: includeWidgetHtml,
        title: title.trim() || conversationTitle || "课程对话导出",
        turns: turnPayloads,
      })

      const url = URL.createObjectURL(result.blob)
      const anchor = document.createElement("a")
      anchor.href = url
      anchor.download = result.filename
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1500)

      setDoneMessage(
        result.kind === "zip"
          ? `已发起保存「${result.filename}」（含正文与 ${result.attachmentCount} 个媒体/交互附件，位于「${attachmentFolder.trim() || "附件"}/」目录）。`
          : `已发起保存单个 Markdown 文件「${result.filename}」。`,
      )
      onExported?.({
        filename: result.filename,
        kind: result.kind,
        turns: selectedTurns.length,
        attachmentCount: result.attachmentCount,
      })
    } catch (err) {
      setError(formatErrorMessage(err, "导出对话失败，请重试。"))
    } finally {
      setExporting(false)
    }
  }

  const cleanFolder = attachmentFolder.trim() || "附件"

  return (
    <div
      className="sn-rich-lightbox"
      ref={dialogRef}
      role="dialog"
      aria-modal="true"
      aria-label="导出对话为 Markdown"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) e.preventDefault()
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.stopPropagation()
          if (!exporting) onClose()
        }
      }}
    >
      <div className="sn-save-note-dialog sn-export-conv-dialog">
        <div className="sn-save-note-head">
          <strong>导出对话为 Markdown（支持 Obsidian）</strong>
          <button
            type="button"
            className="sn-journal-chip-remove"
            aria-label="关闭导出弹窗"
            disabled={exporting}
            onClick={onClose}
          >
            ×
          </button>
        </div>

        <label className="sn-journal-field">
          <span className="sn-journal-label">导出标题 / 文件名</span>
          <input
            type="text"
            className="sn-journal-input"
            value={title}
            maxLength={100}
            disabled={exporting}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>

        <div className="sn-export-flavor-row">
          <span className="sn-journal-label">导出格式风味</span>
          <div className="sn-journal-mode-group" role="radiogroup" aria-label="导出格式风味">
            <button
              type="button"
              role="radio"
              aria-checked={flavor === "obsidian"}
              data-testid="export-flavor-obsidian"
              disabled={exporting}
              className={`sn-journal-mode-btn${flavor === "obsidian" ? " is-active" : ""}`}
              onClick={() => setFlavor("obsidian")}
            >
              Obsidian 风味（OFM）
            </button>
            <button
              type="button"
              role="radio"
              aria-checked={flavor === "standard"}
              data-testid="export-flavor-standard"
              disabled={exporting}
              className={`sn-journal-mode-btn${flavor === "standard" ? " is-active" : ""}`}
              onClick={() => setFlavor("standard")}
            >
              通用标准 Markdown
            </button>
          </div>
        </div>

        <div className="sn-export-folder-box">
          <label className="sn-journal-field" style={{ marginBottom: 0 }}>
            <span className="sn-journal-label">附件文件夹名称（自动记住，匹配你的 Obsidian 附件库）</span>
            <input
              type="text"
              className="sn-journal-input"
              data-testid="export-attachment-folder-input"
              value={attachmentFolder}
              maxLength={40}
              placeholder="例如：附件 或 assets"
              disabled={exporting}
              onChange={(e) => setAttachmentFolder(e.target.value)}
            />
          </label>
          <p className="sn-save-note-hint" style={{ margin: "4px 0 0" }}>
            {flavor === "obsidian"
              ? `Obsidian 最短路径模式：正文写 ![[唯一文件名]]。导入时只需把 .md 放入课程目录、把「${cleanFolder}/」内文件合并进你仓库原有的 /${cleanFolder}，不会多出杂乱文件夹也不会断链。`
              : `标准相对路径模式：正文写 ![](${cleanFolder}/唯一文件名)，解压后任意 Markdown 编辑器即可直接查看图片。`}
          </p>
        </div>

        <div className="sn-export-turns-picker">
          <div className="sn-export-turns-head">
            <span className="sn-journal-label">
              选择要导出的问答轮次（已选 {selectedTurns.length} / {allTurns.length} 轮）
            </span>
            <div className="sn-export-turns-quick">
              <button
                type="button"
                className="sn-rich-action-btn"
                disabled={exporting}
                onClick={() => setSelectedIds(new Set(allTurns.map((t) => t.assistantMessageId)))}
              >
                全选
              </button>
              <button
                type="button"
                className="sn-rich-action-btn"
                disabled={exporting}
                onClick={() => setSelectedIds(new Set())}
              >
                清空
              </button>
            </div>
          </div>
          <div className="sn-export-turns-list">
            {allTurns.map((t) => {
              const checked = selectedIds.has(t.assistantMessageId)
              const imgCount = t.attachments.filter((a) => a.kind === "image").length
              return (
                <label key={t.assistantMessageId} className="sn-export-turn-item">
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={exporting}
                    onChange={() => toggleTurn(t.assistantMessageId)}
                  />
                  <span className="sn-export-turn-idx">第 {t.turnIndex} 轮</span>
                  <span className="sn-export-turn-title">{t.summaryTitle}</span>
                  {imgCount > 0 && <span className="sn-export-turn-tag">{imgCount} 图</span>}
                  {t.hasWidgets && <span className="sn-export-turn-tag">交互微件</span>}
                </label>
              )
            })}
          </div>
        </div>

        <div className="sn-save-note-options">
          <label className="sn-save-note-check">
            <input
              type="checkbox"
              checked={includeQuestion}
              disabled={exporting}
              onChange={(e) => setIncludeQuestion(e.target.checked)}
            />
            <span>成对包含每轮提问与附件</span>
          </label>
          <label className="sn-save-note-check">
            <input
              type="checkbox"
              checked={includeImages}
              disabled={exporting}
              onChange={(e) => setIncludeImages(e.target.checked)}
            />
            <span>导出原图、内联 SVG 与图表高清快照</span>
          </label>
          <label className="sn-save-note-check">
            <input
              type="checkbox"
              data-testid="export-include-widget-html"
              checked={includeWidgetHtml}
              disabled={exporting}
              onChange={(e) => setIncludeWidgetHtml(e.target.checked)}
            />
            <span>
              附带交互微件的离线 .html 文件（取消勾选则只留文字摘要，保持「/{cleanFolder}」纯图片）
            </span>
          </label>
          {selectedTurns.length > 1 && (
            <label className="sn-save-note-check">
              <input
                type="checkbox"
                checked={includeToc}
                disabled={exporting}
                onChange={(e) => setIncludeToc(e.target.checked)}
              />
              <span>在文章顶部生成问答目录</span>
            </label>
          )}
        </div>

        <div className="sn-export-output-hint" data-testid="export-output-hint">
          {likelyZip
            ? `导出形态：包含图片/图表或交互文件，将打包为 .zip（含 ${title.trim() || "对话"}.md + ${cleanFolder}/ 目录）`
            : `导出形态：纯文本/公式/Mermaid，将直接下载单个 .md 文件`}
        </div>

        {error && (
          <div className="sn-journal-alert" role="alert">
            <span>{error}</span>
          </div>
        )}
        {doneMessage && (
          <div className="sn-export-done-banner" role="status" data-testid="export-done-banner">
            {doneMessage}
          </div>
        )}

        <div className="sn-save-note-footer">
          <button
            type="button"
            className="sn-journal-btn"
            disabled={exporting}
            onClick={onClose}
          >
            关闭
          </button>
          <button
            type="button"
            className="sn-journal-btn sn-journal-btn-primary"
            data-testid="export-confirm-btn"
            disabled={exporting || selectedTurns.length === 0}
            data-exam-export="md"
            onClick={() => void handleExport()}
          >
            {exporting ? "正在打包导出…" : `导出 ${selectedTurns.length} 轮`}
          </button>
        </div>
      </div>
    </div>
  )
}
