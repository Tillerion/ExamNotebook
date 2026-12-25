import { Choice } from "./../Choice"
import { AutoGrowTextarea } from "../components/AutoGrowTextarea"
import { WorkspaceImage } from "../../cloud/Media"
import { useEffect, useState } from "react"
import { createPortal } from "react-dom"
import { BookMarked, Check, Image as ImageIcon, Loader2, Sparkles, X } from "lucide-react"
import {
  extractMistakesFromTurn,
  saveChatMistakes,
  type ExtractedMistakeDraft,
  type SaveChatMistakeItemInput,
} from "../forge/forgeApi"
import type { ForgeDifficulty } from "../settings/learningPersonalizationApi"
import { SafeMarkdownContent } from "../markdown/SafeMarkdownContent"

const CANONICAL_REASONS = [
  "条件误读",
  "公式误用",
  "推理失误",
  "方法不当",
  "单位符号",
  "读图失误",
  "粗心大意",
  "知识遗忘",
]

const QUESTION_TYPE_LABELS: Record<string, string> = {
  single_choice: "单选题",
  multiple_choice: "多选题",
  true_false: "判断题",
  fill_blank: "填空题",
  review_only: "解答 / 综合题",
}

interface EditableDraft extends ExtractedMistakeDraft {
  selected: boolean
  keep_images: boolean
  user_note: string
  tagsText: string
  answerText: string
}

export interface ChatMistakeImportModalProps {
  notebookId: string
  conversationId: string
  userMessageId: string
  assistantMessageId: string
  providerId?: string | null
  model?: string | null
  onClose: () => void
  onSaved: (summary: { added: number; existing: number; saveAs: "mistake" | "good" }) => void
}

function formatAnswerForInput(answer: unknown): string {
  if (Array.isArray(answer)) return answer.map(String).join(", ")
  if (typeof answer === "boolean") return answer ? "正确" : "错误"
  if (answer === null || answer === undefined) return ""
  return String(answer)
}

function parseAnswerFromInput(qtype: string, raw: string): unknown {
  const trimmed = raw.trim()
  if (qtype === "true_false") {
    return ["true", "t", "1", "对", "正确"].includes(trimmed.toLowerCase())
  }
  if (qtype === "multiple_choice") {
    return trimmed
      .split(/[,，、\s]+/)
      .map((s) => s.trim().toUpperCase())
      .filter(Boolean)
  }
  return trimmed
}

export function ChatMistakeImportModal({
  notebookId,
  conversationId,
  userMessageId,
  assistantMessageId,
  providerId,
  model,
  onClose,
  onSaved,
}: ChatMistakeImportModalProps) {
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saveAs, setSaveAs] = useState<"mistake" | "good">("mistake")
  const [usedModel, setUsedModel] = useState("")
  const [sourceImages, setSourceImages] = useState<Array<{ id: string; filename: string; preview_url?: string | null }>>([])
  const [drafts, setDrafts] = useState<EditableDraft[]>([])
  const [previewMode, setPreviewMode] = useState(false)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError(null)
    void extractMistakesFromTurn(notebookId, {
      conversation_id: conversationId,
      user_message_id: userMessageId,
      assistant_message_id: assistantMessageId,
      provider_id: providerId ?? undefined,
      model: model ?? undefined,
    })
      .then((res) => {
        if (!active) return
        setUsedModel(res.used_model || "")
        const imgs = (res.source_attachments || []).filter((a) => a.kind === "image")
        setSourceImages(imgs)
        setDrafts(
          res.drafts.map((d) => ({
            ...d,
            selected: true,
            keep_images: imgs.length > 0 && d.has_essential_figure !== false,
            user_note: "",
            tagsText: (d.tags || []).join("，"),
            answerText: formatAnswerForInput(d.answer),
          })),
        )
      })
      .catch((err) => {
        if (!active) return
        setError(err instanceof Error ? err.message : "提炼错题卡片失败，请重试。")
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [assistantMessageId, conversationId, model, notebookId, providerId, userMessageId])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !saving) onClose()
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [onClose, saving])

  const updateDraft = (idx: number, patch: Partial<EditableDraft>) => {
    setDrafts((prev) => prev.map((item, i) => (i === idx ? { ...item, ...patch } : item)))
  }

  const handleConfirmSave = async () => {
    const chosen = drafts.filter((d) => d.selected && d.stem.trim())
    if (chosen.length === 0) {
      setError("请至少勾选一道有效题目后再入库。")
      return
    }
    setSaving(true)
    setError(null)
    try {
      const items: SaveChatMistakeItemInput[] = chosen.map((d) => ({
        question_type: d.question_type,
        stem: d.stem.trim(),
        options: d.options.map((o) => o.trim()).filter(Boolean),
        answer: parseAnswerFromInput(d.question_type, d.answerText),
        explanation: d.explanation.trim(),
        hint: d.hint.trim(),
        knowledge_point: d.knowledge_point.trim(),
        difficulty: d.difficulty,
        tags: d.tagsText
          .split(/[,，、\s]+/)
          .map((t) => t.trim())
          .filter(Boolean)
          .slice(0, 12),
        reasons: saveAs === "mistake" ? d.reasons : [],
        user_note: d.user_note.trim(),
        keep_images: d.keep_images,
      }))
      const res = await saveChatMistakes(notebookId, {
        items,
        save_as: saveAs,
        source_attachment_ids: sourceImages.map((img) => img.id),
      })
      onSaved({ added: res.added, existing: res.existing, saveAs })
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存到错题本失败。")
    } finally {
      setSaving(false)
    }
  }

  const theme =
    typeof document !== "undefined"
      ? document.documentElement.getAttribute("data-theme") || "light"
      : "light"

  return createPortal(
    <div
      className="sn-chat-mistake-backdrop"
      data-theme={theme}
      role="dialog"
      aria-modal="true"
      aria-label="提炼并收录至错题本"
      data-testid="chat-mistake-import-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget && !saving) onClose()
      }}
    >
      <div className="sn-chat-mistake-dialog">
        <header className="sn-chat-mistake-head">
          <div className="sn-chat-mistake-title">
            <BookMarked size={17} />
            <h3>收入错题本 / 好题库</h3>
            {usedModel && <span className="sn-chat-mistake-model">由 {usedModel} 整理</span>}
          </div>
          <button
            type="button"
            className="sn-journal-chip-remove"
            aria-label="关闭弹窗"
            disabled={saving}
            onClick={onClose}
          >
            <X size={16} />
          </button>
        </header>

        <div className="sn-chat-mistake-body">
          {loading ? (
            <div className="sn-chat-mistake-loading">
              <Loader2 size={20} className="sn-spin" />
              <span>正在从题目图片与解答中提炼标准题干、规范答案与解析…</span>
            </div>
          ) : (
            <>
              <div className="sn-chat-mistake-toolbar">
                <div className="sn-chat-mistake-mode" role="radiogroup" aria-label="收录类型">
                  <button
                    type="button"
                    role="radio"
                    aria-checked={saveAs === "mistake"}
                    className={`sn-chat-mistake-mode-btn${saveAs === "mistake" ? " is-active" : ""}`}
                    onClick={() => setSaveAs("mistake")}
                  >
                    记为错题（计入错次）
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={saveAs === "good"}
                    className={`sn-chat-mistake-mode-btn${saveAs === "good" ? " is-active" : ""}`}
                    onClick={() => setSaveAs("good")}
                  >
                    收为好题（错次为 0）
                  </button>
                </div>
                <button
                  type="button"
                  className="sn-journal-link-action"
                  onClick={() => setPreviewMode((v) => !v)}
                >
                  <Sparkles size={13} />
                  {previewMode ? "切换编辑模式" : "预览公式排版"}
                </button>
              </div>

              {sourceImages.length > 0 && (
                <div className="sn-chat-mistake-source-imgs">
                  <span className="sn-chat-mistake-imgs-label">
                    <ImageIcon size={13} />
                    原题配图（{sourceImages.length} 张）
                  </span>
                  <div className="sn-chat-mistake-thumb-row">
                    {sourceImages.map((img) => (
                      <WorkspaceImage
                        key={img.id}
                        src={img.preview_url || ""}
                        alt={img.filename}
                        className="sn-chat-mistake-thumb"
                      />
                    ))}
                  </div>
                </div>
              )}

              {error && (
                <div className="sn-journal-inline-error" role="alert">
                  {error}
                </div>
              )}

              <div className="sn-chat-mistake-list">
                {drafts.map((draft, idx) => (
                  <div key={idx} className="sn-chat-mistake-card">
                    <div className="sn-chat-mistake-card-head">
                      <label className="sn-chat-mistake-select">
                        <input
                          type="checkbox"
                          checked={draft.selected}
                          onChange={(e) => updateDraft(idx, { selected: e.target.checked })}
                        />
                        <strong>
                          第 {idx + 1} 题 · {QUESTION_TYPE_LABELS[draft.question_type] ?? draft.question_type}
                        </strong>
                      </label>
                      {sourceImages.length > 0 && (
                        <label className="sn-chat-mistake-keep-img">
                          <input
                            type="checkbox"
                            checked={draft.keep_images}
                            onChange={(e) => updateDraft(idx, { keep_images: e.target.checked })}
                          />
                          <span>附带原题配图</span>
                        </label>
                      )}
                    </div>

                    {previewMode ? (
                      <div className="sn-chat-mistake-preview">
                        <div className="sn-chat-mistake-preview-block">
                          <span className="sn-chat-mistake-field-label">题干预览</span>
                          <SafeMarkdownContent content={draft.stem} />
                        </div>
                        {draft.options.length > 0 && (
                          <ul className="sn-chat-mistake-preview-opts">
                            {draft.options.map((o, oi) => (
                              <li key={oi}>
                                <SafeMarkdownContent content={o} />
                              </li>
                            ))}
                          </ul>
                        )}
                        <div className="sn-chat-mistake-preview-block">
                          <span className="sn-chat-mistake-field-label">参考答案</span>
                          <SafeMarkdownContent content={draft.answerText || "（未填写）"} />
                        </div>
                        <div className="sn-chat-mistake-preview-block">
                          <span className="sn-chat-mistake-field-label">独立解析</span>
                          <SafeMarkdownContent content={draft.explanation || "（未填写）"} />
                        </div>
                      </div>
                    ) : (
                      <div className="sn-chat-mistake-fields">
                        <div className="sn-chat-mistake-meta-grid">
                          <label>
                            <span>题型</span>
                            <Choice
                              value={draft.question_type}
                              onChange={(e) =>
                                updateDraft(idx, {
                                  question_type: e.target.value as EditableDraft["question_type"],
                                })
                              }
                            >
                              <option value="single_choice">单选题</option>
                              <option value="multiple_choice">多选题</option>
                              <option value="true_false">判断题</option>
                              <option value="fill_blank">填空题</option>
                              <option value="review_only">解答 / 综合题</option>
                            </Choice>
                          </label>
                          <label>
                            <span>知识板块</span>
                            <input
                              type="text"
                              value={draft.knowledge_point}
                              placeholder="如：关系模式规范化"
                              onChange={(e) => updateDraft(idx, { knowledge_point: e.target.value })}
                            />
                          </label>
                          <label>
                            <span>难度</span>
                            <Choice
                              value={draft.difficulty}
                              onChange={(e) =>
                                updateDraft(idx, { difficulty: e.target.value as ForgeDifficulty })
                              }
                            >
                              <option value="L1">L1 基础</option>
                              <option value="L2">L2 简单</option>
                              <option value="L3">L3 中等</option>
                              <option value="L4">L4 较难</option>
                              <option value="L5">L5 压轴</option>
                            </Choice>
                          </label>
                          <label>
                            <span>标签（逗号分隔）</span>
                            <input
                              type="text"
                              value={draft.tagsText}
                              placeholder="如：BCNF, 候选码"
                              onChange={(e) => updateDraft(idx, { tagsText: e.target.value })}
                            />
                          </label>
                        </div>

                        <label className="sn-chat-mistake-textarea-field">
                          <span>标准题干（支持 Markdown 与 LaTeX）</span>
                          <textarea
                            rows={3}
                            value={draft.stem}
                            onChange={(e) => updateDraft(idx, { stem: e.target.value })}
                          />
                        </label>

                        {(draft.question_type === "single_choice" ||
                          draft.question_type === "multiple_choice") && (
                          <label className="sn-chat-mistake-textarea-field">
                            <span>选项（每行一个，如 A. ...）</span>
                            <textarea
                              rows={4}
                              value={draft.options.join("\n")}
                              onChange={(e) =>
                                updateDraft(idx, {
                                  options: e.target.value.split("\n"),
                                })
                              }
                            />
                          </label>
                        )}

                        <label className="sn-chat-mistake-textarea-field">
                          <span>标准答案</span>
                          <textarea
                            rows={2}
                            value={draft.answerText}
                            onChange={(e) => updateDraft(idx, { answerText: e.target.value })}
                          />
                        </label>

                        <label className="sn-chat-mistake-textarea-field">
                          <span>独立规范解析</span>
                          <textarea
                            rows={4}
                            value={draft.explanation}
                            onChange={(e) => updateDraft(idx, { explanation: e.target.value })}
                          />
                        </label>

                        <label className="sn-chat-mistake-input-field">
                          <span>一句话思路提示（可选）</span>
                          <AutoGrowTextarea
                            minRows={1}
                            maxRows={3}
                            allowNewlines={false}
                            value={draft.hint}
                            placeholder="如：先求闭包确认候选码，再逐一核对非主属性依赖"
                            onChange={(e) => updateDraft(idx, { hint: e.target.value })}
                          />
                        </label>

                        {saveAs === "mistake" && (
                          <div className="sn-chat-mistake-reasons">
                            <span>易错原因：</span>
                            {CANONICAL_REASONS.map((reason) => {
                              const on = draft.reasons.includes(reason)
                              return (
                                <button
                                  key={reason}
                                  type="button"
                                  className={`sn-chat-mistake-reason-chip${on ? " is-active" : ""}`}
                                  onClick={() => {
                                    const next = on
                                      ? draft.reasons.filter((r) => r !== reason)
                                      : [...draft.reasons, reason]
                                    updateDraft(idx, { reasons: next })
                                  }}
                                >
                                  {reason}
                                </button>
                              )
                            })}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}
        </div>

        <footer className="sn-chat-mistake-foot">
          <button
            type="button"
            className="sn-chat-mistake-btn"
            disabled={saving}
            onClick={onClose}
          >
            取消
          </button>
          <button
            type="button"
            className="sn-chat-mistake-btn is-primary"
            disabled={loading || saving || drafts.every((d) => !d.selected)}
            data-testid="chat-mistake-confirm-save-btn"
            onClick={() => void handleConfirmSave()}
          >
            {saving ? (
              <>
                <Loader2 size={14} className="sn-spin" />
                正在入库…
              </>
            ) : (
              <>
                <Check size={14} />
                确认收入{saveAs === "good" ? "好题库" : "错题本"}（
                {drafts.filter((d) => d.selected).length} 题）
              </>
            )}
          </button>
        </footer>
      </div>
    </div>,
    (typeof document !== "undefined"
      ? (document.querySelector(".sn-workspace") as HTMLElement | null) ?? document.body
      : null) as HTMLElement,
  )
}
